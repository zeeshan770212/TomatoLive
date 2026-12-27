import uuid
from typing import Any, Literal, Self

from fastapi import APIRouter
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.exc import OperationalError
from starlette.concurrency import run_in_threadpool

from app.api.types import UtcDatetime, errors, text
from app.config import get_settings
from app.errors import DependencyUnavailableError
from app.infrastructure.limits import allow
from app.modules.auth.dependencies import CurrentUser
from app.modules.support import service
from app.modules.support.delays import Confidence, Reason

router = APIRouter(prefix="/api/support", tags=["support"])


class SupportRequest(BaseModel):
    order_id: uuid.UUID | None = Field(
        None, description="A customer may leave this out to ask about their latest order"
    )
    question: text(2000) | None = Field(None, examples=["Where is my order?"])  # type: ignore[valid-type]
    mode: Literal["CUSTOMER_SUPPORT", "DELAY_CLASSIFICATION"] = "CUSTOMER_SUPPORT"

    @model_validator(mode="before")
    @classmethod
    def _accept_other_names(cls, data: Any) -> Any:
        if isinstance(data, dict) and "question" not in data:
            for name in ("message", "query"):
                if name in data:
                    return {**data, "question": data[name]}
        return data

    @model_validator(mode="after")
    def _needs_a_question(self) -> Self:
        if self.mode == "CUSTOMER_SUPPORT" and self.question is None:
            raise ValueError("question is required")
        return self


class Evidence(BaseModel):
    source: str
    value: str | int | float
    unit: str | None = None
    observed_at: UtcDatetime


class SupportAnswer(BaseModel):
    order_id: uuid.UUID
    answer: str
    grounded: Literal[True] = True
    generated_by: Literal["model", "template"]
    delay_reason: Reason | None = Field(
        description="Which stage has taken too long, by fixed rules. Null if none has"
    )
    evidence: list[Evidence]


class DelayClassification(BaseModel):
    order_id: uuid.UUID
    delay_reason: Reason
    summary: str
    evidence: dict[str, Any]
    confidence: Confidence


@router.post("/ask", summary="Ask about an order", responses=errors(401, 403, 404, 429, 503))
async def ask(body: SupportRequest, principal: CurrentUser) -> SupportAnswer | DelayClassification:
    """Answers questions such as "Where is my order?" and "Why is it late?" from order data.

    The AI reads the order through tools. An answer that states anything the tools did not
    return is replaced by a plain one, as it is when the AI is unavailable; `generated_by` says
    which you got.

    With `"mode": "DELAY_CLASSIFICATION"`, an admin gets the delay reason and its evidence.
    """
    limit = get_settings().rate_limit_support_per_minute
    await run_in_threadpool(allow, "support", principal.user_id, limit)
    try:
        if body.mode == "DELAY_CLASSIFICATION":
            order_id, delay = await run_in_threadpool(
                service.classify_for_operations, principal, body.order_id
            )
            return DelayClassification(
                order_id=order_id,
                delay_reason=delay.reason,
                summary=delay.summary,
                evidence=delay.evidence,
                confidence=delay.confidence,
            )
        assert body.question is not None
        toolbox, answer, written_by = await service.ask(principal, body.order_id, body.question)
    except OperationalError as error:
        raise DependencyUnavailableError(
            "Order data cannot be read right now", code="AI_SUPPORT_UNAVAILABLE"
        ) from error
    return SupportAnswer(
        order_id=toolbox.facts.order_id,
        answer=answer,
        generated_by=written_by,
        delay_reason=None if toolbox.delay.reason == "UNKNOWN" else toolbox.delay.reason,
        evidence=[Evidence(**item) for item in toolbox.evidence()],
    )
