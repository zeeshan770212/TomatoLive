import time

from app.infrastructure.redis import WORKER_HEARTBEAT, get_redis
from app.workers.celery_app import celery_app

HEARTBEAT_TTL_SECONDS = 45


@celery_app.task(name="system.heartbeat")
def heartbeat() -> None:
    """Proves scheduler, broker, and worker all work: the key expires if any one stops."""
    get_redis().set(WORKER_HEARTBEAT, int(time.time()), ex=HEARTBEAT_TTL_SECONDS)
