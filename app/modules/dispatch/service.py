import logging
import uuid

from sqlalchemy import select

from app.infrastructure.database import transaction
from app.models import DispatchSession, Order

logger = logging.getLogger(__name__)


def start_dispatch(order_id: uuid.UUID) -> bool:
    """Return whether the order still needs a rider.

    The offer engine is Phase D. Until then this only reads, so a repeated message is
    harmless and the session stays `SEARCHING` for the engine to pick up.
    """
    with transaction() as session:
        waiting = session.scalar(
            select(DispatchSession.id)
            .join(Order, Order.id == DispatchSession.order_id)
            .where(
                Order.id == order_id,
                Order.status == "READY",
                DispatchSession.status == "SEARCHING",
            )
        )
    logger.info(
        "dispatch.job_started", extra={"order_id": order_id, "needs_rider": waiting is not None}
    )
    return waiting is not None
