"""Delivers outbox events, at least once (Document 01, Section 10).

Events are claimed under a lease in one short transaction, sent with no locks held, and then
marked. A crash between sending and marking sends the event again, so consumers must be
idempotent. An event is never dropped: failures back off and stay visible as pending.
"""

import json
import logging
import socket
import uuid
from collections.abc import Sequence
from datetime import timedelta

from kombu.exceptions import OperationalError as BrokerError
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError
from sqlalchemy import func, or_, select, update

from app.config import get_settings
from app.infrastructure.database import transaction
from app.infrastructure.redis import get_redis, order_channel
from app.models import ORDER_STATUSES, OutboxEvent
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)

LEASE = timedelta(seconds=60)
MAX_BACKOFF_SECONDS = 60
MAX_BATCHES = 10
_UNREACHABLE = (BrokerError, RedisConnectionError, RedisTimeoutError)


def publish_pending() -> int:
    """Publish due events and return how many were sent."""
    owner = f"{socket.gethostname()}:{uuid.uuid4().hex[:8]}"
    batch_size = get_settings().outbox_batch_size
    total = 0
    for _ in range(MAX_BATCHES):
        events = _claim(owner, batch_size)
        sent, failed = _send(events)
        _record(owner, sent, failed)
        total += len(sent)
        if failed or len(events) < batch_size:
            break
    if total:
        logger.info("outbox.published", extra={"count": total})
    return total


def _claim(owner: str, limit: int) -> Sequence[OutboxEvent]:
    now = func.clock_timestamp()
    with transaction() as session:
        events = session.scalars(
            select(OutboxEvent)
            .where(
                OutboxEvent.published_at.is_(None),
                OutboxEvent.available_at <= now,
                or_(OutboxEvent.locked_at.is_(None), OutboxEvent.locked_at < now - LEASE),
            )
            .order_by(OutboxEvent.available_at, OutboxEvent.created_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        ).all()
        if events:
            session.execute(
                update(OutboxEvent)
                .where(OutboxEvent.id.in_([e.id for e in events]))
                .values(locked_at=now, locked_by=owner)
                .execution_options(synchronize_session=False)
            )
        return events


def _send(events: Sequence[OutboxEvent]) -> tuple[list[uuid.UUID], dict[uuid.UUID, str]]:
    sent: list[uuid.UUID] = []
    failed: dict[uuid.UUID, str] = {}
    for event in events:
        try:
            deliver(event)
        except Exception as exc:  # one bad event must not block the others
            failed[event.id] = type(exc).__name__
            logger.error(
                "outbox.event_failed",
                extra={
                    "event_id": event.id,
                    "event_type": event.event_type,
                    "attempts": event.attempts + 1,
                    "error_type": type(exc).__name__,
                },
            )
            if isinstance(exc, _UNREACHABLE):
                break  # the rest would only time out one by one
        else:
            sent.append(event.id)
    return sent, failed


def _record(owner: str, sent: list[uuid.UUID], failed: dict[uuid.UUID, str]) -> None:
    now = func.clock_timestamp()
    with transaction() as session:
        if sent:
            session.execute(
                update(OutboxEvent)
                .where(OutboxEvent.id.in_(sent))
                .values(
                    published_at=now,
                    attempts=OutboxEvent.attempts + 1,
                    locked_at=None,
                    locked_by=None,
                    last_error=None,
                )
            )
        for event_id, error in failed.items():
            delay = func.least(func.power(2, OutboxEvent.attempts), MAX_BACKOFF_SECONDS)
            session.execute(
                update(OutboxEvent)
                .where(OutboxEvent.id == event_id, OutboxEvent.locked_by == owner)
                .values(
                    available_at=now + delay * timedelta(seconds=1),
                    attempts=OutboxEvent.attempts + 1,
                    last_error=error,
                )
            )
        # Releases the failed events and any that were claimed but not tried.
        session.execute(
            update(OutboxEvent)
            .where(OutboxEvent.locked_by == owner)
            .values(locked_at=None, locked_by=None)
        )


def deliver(event: OutboxEvent) -> None:
    """Send one event to whoever consumes it."""
    order_id = event.payload["order_id"]
    if event.event_type in ("ORDER_READY", "DISPATCH_RETRY"):
        celery_app.send_task(
            "dispatch.order",
            kwargs={"order_id": order_id, "event_id": str(event.id)},
            task_id=str(event.id),
            retry=False,  # the outbox already retries
        )
    if event.event_type == "REFUND_REQUIRED":
        celery_app.send_task("payments.refund", kwargs={"order_id": order_id}, retry=False)

    status = event.event_type.removeprefix("ORDER_")
    if status in ORDER_STATUSES:
        _notify(event, "status", status=status)
    if event.event_type == "RIDER_ASSIGNED":
        _notify(event, "assignment", rider_id=event.payload["rider_id"])


def _notify(event: OutboxEvent, name: str, **data: str) -> None:
    """Tell the order's live trackers. Nobody may be listening, and that is fine."""
    order_id = event.payload["order_id"]
    content = {"order_id": order_id, "occurred_at": event.created_at.isoformat(), **data}
    get_redis().publish(order_channel(order_id), json.dumps({"event": name, "data": content}))
