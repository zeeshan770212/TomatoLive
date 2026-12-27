"""Celery entry points. Each one calls a service and may safely run more than once."""

import logging
import time
import uuid

from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError
from sqlalchemy.exc import OperationalError

from app.config import get_settings
from app.infrastructure.redis import WORKER_HEARTBEAT, get_redis
from app.modules.auth.cleanup import remove_stale
from app.modules.dispatch.engine import dispatch
from app.modules.dispatch.recovery import expire_offers, find_violations, resume_searches
from app.modules.locations.store import remove_offline
from app.modules.orders.timeouts import cancel_overdue
from app.modules.payments.gateway import check_unconfirmed
from app.modules.payments.refunds import refund, refund_due
from app.workers.celery_app import celery_app
from app.workers.publisher import publish_pending

HEARTBEAT_TTL_SECONDS = 45

logger = logging.getLogger(__name__)
settings = get_settings()

# For work that arrives as a message. Only infrastructure failures are retried; a business
# outcome is final. Periodic tasks need no retry, because the next tick is one.
RETRY = {
    "autoretry_for": (OperationalError, RedisConnectionError, RedisTimeoutError),
    "max_retries": settings.dispatch_max_task_retries,
    "retry_backoff": settings.dispatch_retry_base_seconds,
    "retry_backoff_max": settings.dispatch_retry_max_seconds,
    "retry_jitter": True,
}


@celery_app.task(name="system.heartbeat")
def heartbeat() -> None:
    """Proves scheduler, broker, and worker all work: the key expires if any one stops."""
    get_redis().set(WORKER_HEARTBEAT, int(time.time()), ex=HEARTBEAT_TTL_SECONDS)


@celery_app.task(name="outbox.publish")
def publish_outbox() -> None:
    publish_pending()


@celery_app.task(name="locations.sweep")
def sweep_locations() -> None:
    remove_offline()


@celery_app.task(name="orders.cancel_overdue")
def cancel_overdue_orders() -> None:
    cancel_overdue()


@celery_app.task(name="payments.refund", **RETRY)
def refund_order(order_id: str) -> None:
    refund(uuid.UUID(order_id))


@celery_app.task(name="payments.refund_due")
def refund_waiting_orders() -> None:
    refund_due()


@celery_app.task(name="payments.check_unconfirmed")
def check_unconfirmed_payments() -> None:
    check_unconfirmed()


@celery_app.task(name="auth.cleanup")
def clean_up_sign_ins() -> None:
    remove_stale()


@celery_app.task(name="dispatch.order", **RETRY)
def dispatch_order(order_id: str, event_id: str) -> None:
    outcome = dispatch(uuid.UUID(order_id))
    logger.info("dispatch.job_finished", extra={"order_id": order_id, "outcome": outcome})


@celery_app.task(name="dispatch.recover")
def recover_dispatch() -> None:
    if expire_offers() + resume_searches():
        publish_pending()  # do not make these orders wait for the next poll as well


@celery_app.task(name="dispatch.check_invariants")
def check_invariants() -> None:
    find_violations()
