"""Four-digit codes that prove who the food was handed to.

The rider shows the pickup code and the restaurant types it in. The customer gives the delivery
code and the rider types it in. Orders of the evaluation hook have none: their status changes
are exactly those of the brief.
"""

import secrets
from datetime import datetime, timedelta

from app.errors import ConflictError
from app.models import Order

TRIES = 5
LOCK = timedelta(minutes=5)


def new_codes() -> dict[str, str]:
    pickup = delivery = _digits()
    while delivery == pickup:  # so that neither can be mistaken for the other
        delivery = _digits()
    return {"pickup_code": pickup, "delivery_code": delivery}


def _digits() -> str:
    return f"{secrets.randbelow(10_000):04}"


def check_code(
    order: Order, expected: str, given: str | None, whose: str, now: datetime
) -> ConflictError | None:
    """Why the code is refused, or None. The caller holds the order's lock, and must commit
    the counted failure, so the refusal is returned rather than raised."""
    if given is None:
        return ConflictError(f"Enter the {whose}'s 4-digit code", code="CODE_REQUIRED")
    if order.code_locked_until and order.code_locked_until > now:
        minutes = -(-(order.code_locked_until - now).seconds // 60) or 1
        return ConflictError(
            f"Too many wrong codes. Try again in {minutes} min, or ask Tomato Live for help.",
            code="CODE_LOCKED",
        )
    if secrets.compare_digest(given, expected):
        order.code_failures, order.code_locked_until = 0, None
        return None
    order.code_failures += 1
    left = TRIES - order.code_failures
    if left <= 0:
        order.code_failures, order.code_locked_until = 0, now + LOCK
        return ConflictError(
            "Too many wrong codes. Try again in 5 min, or ask Tomato Live for help.",
            code="CODE_LOCKED",
        )
    return ConflictError(
        f"That isn't the {whose}'s code for this order. {left} {'try' if left == 1 else 'tries'} "
        "left.",
        code="WRONG_CODE",
        details={"tries_left": left},
    )
