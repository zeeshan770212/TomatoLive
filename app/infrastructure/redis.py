"""Redis data-plane client and the only definitions of its key and channel names.

Rider and tracking names are fixed by Document 05. Celery uses its own database.
"""

from functools import lru_cache

import redis
from redis.backoff import ConstantBackoff
from redis.retry import Retry

from app.config import get_settings

RIDERS_GEO = "riders:geo:city"
RIDERS_LAST_SEEN = "riders:last_seen"
WORKER_HEARTBEAT = "worker:heartbeat"


def rider_location_key(rider_id: object) -> str:
    return f"rider:location:{rider_id}"


def auth_active_key(user_id: object, session_id: object) -> str:
    return f"auth:active:{user_id}:{session_id}"


def limit_key(scope: str, subject: object, window: int) -> str:
    return f"limit:{scope}:{subject}:{window}"


def road_key(path: str) -> str:
    return f"road:2:{path}"


def place_key(question: str) -> str:
    return f"place:{question}"


def rider_channel(rider_id: object) -> str:
    return f"tracking:rider:{rider_id}"


def order_channel(order_id: object) -> str:
    return f"tracking:order:{order_id}"


def connect(url: str) -> redis.Redis:
    """Short timeouts, and one quick retry for a connection dropped by a Redis restart.

    The library's default retries back off for seconds, which would tie up request threads
    during an outage.
    """
    return redis.Redis.from_url(
        url,
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
        health_check_interval=30,
        retry=Retry(ConstantBackoff(0.05), 1),
    )


@lru_cache
def get_redis() -> redis.Redis:
    """The application's client. Created on first use; safe to share between threads."""
    return connect(get_settings().redis_url.get_secret_value())


def check_redis() -> None:
    get_redis().ping()
