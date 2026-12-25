"""Redis data-plane client and the only definitions of its key and channel names.

Names are fixed by Document 08, Section 5.1. Celery uses its own database.
"""

from functools import lru_cache

import redis

from app.config import get_settings

RIDERS_GEO = "riders:geo:city"
RIDERS_LAST_SEEN = "riders:last_seen"
WORKER_HEARTBEAT = "worker:heartbeat"


def rider_location_key(rider_id: object) -> str:
    return f"rider:location:{rider_id}"


def auth_active_key(user_id: object) -> str:
    return f"auth:active:{user_id}"


def rider_channel(rider_id: object) -> str:
    return f"tracking:rider:{rider_id}"


def order_channel(order_id: object) -> str:
    return f"tracking:order:{order_id}"


@lru_cache
def get_redis() -> redis.Redis:
    """Lazy and thread-safe; short timeouts so a Redis outage fails fast."""
    return redis.Redis.from_url(
        get_settings().redis_url.get_secret_value(),
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
        health_check_interval=30,
    )


def check_redis() -> None:
    get_redis().ping()
