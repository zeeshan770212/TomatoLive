"""Cancels orders that waited too long, so that none waits for ever (Document 03, Section 8.8).

Only steps where nobody holds the food are timed out. Once a rider is assigned, people sort it
out: the operations screen marks such orders as late.
"""

import logging
import uuid
from datetime import timedelta
from functools import partial

from sqlalchemy import ColumnElement, and_, case, func, or_, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.infrastructure.database import run_in_transaction, transaction
from app.infrastructure.locks import RowLocks
from app.models import ACTIVE_ASSIGNMENT, Assignment, Order, Payment
from app.modules.orders.transitions import cancel

logger = logging.getLogger(__name__)

BATCH = 100


def _overdue() -> dict[str, ColumnElement[bool]]:
    """Why an order is cancelled, as the customer reads it, and when that applies."""
    settings = get_settings()

    def before(minutes: int) -> ColumnElement[object]:
        return func.clock_timestamp() - timedelta(minutes=minutes)

    paid_at = (
        select(func.max(Payment.succeeded_at))
        .where(Payment.order_id == Order.id)
        .correlate(Order)
        .scalar_subquery()
    )
    has_rider = (
        select(Assignment.id)
        .where(Assignment.order_id == Order.id, Assignment.status.in_(ACTIVE_ASSIGNMENT))
        .correlate(Order)
        .exists()
    )
    return {
        "The payment was not completed in time.": and_(
            Order.status == "PLACED",
            Order.payment_status != "SUCCEEDED",
            Order.created_at < before(settings.order_payment_timeout_minutes),
        ),
        "The restaurant did not respond in time.": and_(
            Order.status == "PLACED",
            Order.payment_status == "SUCCEEDED",
            paid_at < before(settings.order_accept_timeout_minutes),
        ),
        "The restaurant could not finish the food in time.": and_(
            Order.status == "ACCEPTED",
            func.coalesce(Order.ready_by, Order.accepted_at)
            < before(settings.order_preparation_grace_minutes),
        ),
        "No rider was available to collect the food.": and_(
            Order.status == "READY",
            Order.ready_at < before(settings.order_rider_search_timeout_minutes),
            ~has_rider,
        ),
    }


def cancel_overdue() -> int:
    """Returns how many were cancelled. Safe to run at the same time as itself."""
    with transaction() as session:
        due = session.scalars(select(Order.id).where(or_(*_overdue().values())).limit(BATCH)).all()
    return sum(run_in_transaction(partial(_cancel_if_due, order_id)) for order_id in due)


def _cancel_if_due(order_id: uuid.UUID, session: Session) -> bool:
    locks = RowLocks(session)
    order = locks.order(order_id)
    # Decided again under the lock: the restaurant or a rider may have accepted just now.
    why = case(*((condition, reason) for reason, condition in _overdue().items()))
    reason = session.scalar(select(why).where(Order.id == order_id))
    if order is None or reason is None:
        return False
    waiting = order.status
    cancel(session, locks, order, "SYSTEM", None, reason, {"timed_out": True})
    logger.info("orders.timed_out", extra={"order_id": order_id, "waiting_status": waiting})
    return True
