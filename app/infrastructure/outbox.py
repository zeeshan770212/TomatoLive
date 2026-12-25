"""Transactional outbox: events commit or roll back together with the state they describe."""

import uuid
from typing import Any

from sqlalchemy.orm import Session

from app.models import OutboxEvent

PAYLOAD_VERSION = 1


def enqueue_order_event(
    session: Session, order_id: uuid.UUID, event_type: str, **data: Any
) -> None:
    """Payloads carry identifiers only; consumers read current state from PostgreSQL."""
    session.add(
        OutboxEvent(
            aggregate_type="order",
            aggregate_id=order_id,
            event_type=event_type,
            payload={"version": PAYLOAD_VERSION, "order_id": str(order_id), **data},
        )
    )
