"""Celery entry points. Each one calls a service and may safely run more than once."""

import time
import uuid

from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError
from sqlalchemy.exc import OperationalError

from app.config import get_settings
from app.infrastructure.redis import WORKER_HEARTBEAT, get_redis
from app.modules.dispatch.service import start_dispatch
from app.modules.locations.store import remove_offline
from app.workers.celery_app import celery_app
from app.workers.publisher import publish_pending

HEARTBEAT_TTL_SECONDS = 45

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


@celery_app.task(name="dispatch.order", **RETRY)
def dispatch_order(order_id: str, event_id: str) -> None:
    start_dispatch(uuid.UUID(order_id))
