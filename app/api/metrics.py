"""Prometheus endpoint. Backlogs are measured when scraped, from PostgreSQL and Redis, because
the worker processes that cause them expose no metrics of their own."""

import logging
import math
import os
from contextlib import suppress
from functools import lru_cache
from pathlib import Path

import redis
from fastapi import APIRouter, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    REGISTRY,
    CollectorRegistry,
    Gauge,
    generate_latest,
    multiprocess,
)
from redis.exceptions import RedisError
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from app.config import get_settings
from app.infrastructure.database import transaction
from app.infrastructure.redis import RIDERS_LAST_SEEN, connect, get_redis
from app.models import OutboxEvent

router = APIRouter()
logger = logging.getLogger(__name__)

OUTBOX_PENDING = Gauge(
    "outbox_pending_events", "Events not yet published", multiprocess_mode="mostrecent"
)
OUTBOX_FAILING = Gauge(
    "outbox_failing_events",
    "Pending events that failed at least once",
    multiprocess_mode="mostrecent",
)
OUTBOX_AGE = Gauge(
    "outbox_oldest_pending_seconds",
    "Age of the oldest pending event",
    multiprocess_mode="mostrecent",
)
QUEUE_DEPTH = Gauge(
    "celery_queue_depth", "Messages waiting for a worker", ["queue"], multiprocess_mode="mostrecent"
)
RIDERS_ONLINE = Gauge(
    "riders_online_current", "Riders who sent a ping recently", multiprocess_mode="mostrecent"
)


@router.get("/metrics", include_in_schema=False)
def metrics() -> Response:
    _measure_outbox()
    _measure_redis()
    return Response(generate_latest(_registry()), media_type=CONTENT_TYPE_LATEST)


def _registry() -> CollectorRegistry:
    """Every API process answers for all of them: a scrape reaches only one."""
    directory = os.environ.get("PROMETHEUS_MULTIPROC_DIR")
    if not directory:
        return REGISTRY
    for file in Path(directory).glob("gauge_live*_*.db"):
        pid = int(file.stem.rpartition("_")[2])
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            # It crashed, and its streams went with it. Another scrape may be tidying up too.
            with suppress(FileNotFoundError):
                multiprocess.mark_process_dead(pid)  # type: ignore[no-untyped-call]
    registry = CollectorRegistry()
    multiprocess.MultiProcessCollector(registry)  # type: ignore[no-untyped-call]
    return registry


def _measure_outbox() -> None:
    age = func.extract("epoch", func.clock_timestamp() - func.min(OutboxEvent.created_at))
    query = select(
        func.count(), func.count().filter(OutboxEvent.attempts > 0), func.coalesce(age, 0)
    ).where(OutboxEvent.published_at.is_(None))
    try:
        with transaction() as session:
            pending, failing, oldest = session.execute(query).one()
    except SQLAlchemyError as exc:
        # NaN, not the last value: a frozen number would look healthy.
        pending = failing = oldest = math.nan
        logger.warning("metrics.database_failed", extra={"error_type": type(exc).__name__})
    OUTBOX_PENDING.set(pending)
    OUTBOX_FAILING.set(failing)
    OUTBOX_AGE.set(float(oldest))


def _measure_redis() -> None:
    depths = {"dispatch": math.nan, "maintenance": math.nan}
    online = math.nan
    try:
        for queue in depths:
            depths[queue] = _broker().llen(queue)
        seconds, _ = get_redis().time()
        cutoff = (seconds - get_settings().rider_offline_seconds) * 1000
        online = get_redis().zcount(RIDERS_LAST_SEEN, cutoff, "+inf")
    except RedisError as exc:
        logger.warning("metrics.redis_failed", extra={"error_type": type(exc).__name__})
    for queue, depth in depths.items():
        QUEUE_DEPTH.labels(queue).set(depth)
    RIDERS_ONLINE.set(online)


@lru_cache
def _broker() -> redis.Redis:
    return connect(get_settings().celery_broker_url.get_secret_value())
