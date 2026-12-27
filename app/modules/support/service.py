import asyncio
import logging
import re
import uuid
from typing import Literal

from prometheus_client import Counter
from starlette.concurrency import run_in_threadpool

from app.config import get_settings
from app.errors import ForbiddenError, InvalidInputError
from app.infrastructure.database import transaction
from app.models import DelayAssessment
from app.modules.auth.dependencies import Principal
from app.modules.support.delays import Delay
from app.modules.support.facts import latest_order_id, load_facts
from app.modules.support.grounding import problem
from app.modules.support.provider import ProviderError, get_provider
from app.modules.support.tools import Toolbox

logger = logging.getLogger(__name__)

ANSWERS = Counter("support_answers_total", "Support answers", ["written_by", "reason"])
_ABOUT_DELAY = re.compile(
    r"\b(late|delay\w*|why|slow|long|stuck|waiting|overdue|problem|wrong|hold ?up)\b",
    re.IGNORECASE,
)


async def ask(
    principal: Principal, order_id: uuid.UUID | None, question: str
) -> tuple[Toolbox, str, Literal["model", "template"]]:
    if order_id is None:
        if principal.role != "CUSTOMER":
            raise InvalidInputError("order_id is required")
        order_id = await run_in_threadpool(latest_order_id, principal.user_id)
    facts = await run_in_threadpool(load_facts, principal, order_id)
    toolbox = Toolbox(facts)

    reason = "not_configured"
    if provider := get_provider():
        # One deadline for the whole exchange, and no database connection is held meanwhile.
        try:
            async with asyncio.timeout(get_settings().ai_request_timeout_seconds):
                answer = await provider.answer(question, toolbox)
            fault = problem(answer, toolbox)
            if fault is None:
                ANSWERS.labels("model", "ok").inc()
                return toolbox, answer, "model"
            reason = fault
        except TimeoutError:
            reason = "timeout"
        except ProviderError as error:
            reason = "provider_failed"
            logger.warning("support.provider_failed", extra={"error": str(error)})
        logger.info("support.fallback", extra={"order_id": order_id, "reason": reason})
    ANSWERS.labels("template", reason).inc()
    toolbox = Toolbox(facts)  # forget what the AI used; the evidence is now the template's
    return toolbox, _template(question, toolbox), "template"


def _template(question: str, toolbox: Toolbox) -> str:
    """A correct answer without AI."""
    facts = toolbox.facts
    toolbox.call("get_order_status")
    parts = [toolbox.meaning()]
    if facts.food_minutes is not None:
        minutes = "1 minute" if facts.food_minutes == 1 else f"{facts.food_minutes} minutes"
        parts.append(f"The food should be ready in about {minutes}.")
    if facts.status == "PLACED" and facts.payment_status != "SUCCEEDED":
        parts = ["The order is placed and we are waiting for the payment to be confirmed."]
    if facts.status == "READY":
        parts = [
            "The food is ready and a rider is on the way to collect it."
            if facts.rider_assigned
            else "The food is ready and we are looking for a rider."
        ]
    if _ABOUT_DELAY.search(question):
        toolbox.call("classify_delay")
        parts.append(toolbox.delay.summary)
    if facts.rider_assigned and not facts.finished:
        location, eta = toolbox.call("get_rider_location"), toolbox.call("get_order_eta")
        if location["available"]:
            parts.append(f"The rider is about {location['km_from_customer']} km from you.")
        else:
            parts.append(location["reason"])
        if eta["available"]:
            minutes = "1 minute" if eta["minutes"] == 1 else f"{eta['minutes']} minutes"
            parts.append(f"The latest estimate is approximately {minutes}.")
    return " ".join(parts)


def classify_for_operations(
    principal: Principal, order_id: uuid.UUID | None
) -> tuple[uuid.UUID, Delay]:
    """Decide and record the delay reason. Staff only: it exposes how dispatch went."""
    if principal.role != "ADMIN":
        raise ForbiddenError("Only operations staff may classify delays")
    if order_id is None:
        raise InvalidInputError("order_id is required")
    delay = Toolbox(load_facts(principal, order_id)).delay
    with transaction() as session:
        session.add(
            DelayAssessment(
                order_id=order_id,
                reason_code=delay.reason,
                # The numeric column stays empty: the label is a judgement, not a probability.
                evidence={**delay.evidence, "confidence": delay.confidence},
                classifier_type="RULE_BASED",
                created_by_user_id=principal.user_id,
            )
        )
    return order_id, delay
