"""Container health check: exits non-zero when no heartbeat task has run recently."""

import sys

from app.infrastructure.redis import WORKER_HEARTBEAT, get_redis

if __name__ == "__main__":
    sys.exit(0 if get_redis().exists(WORKER_HEARTBEAT) else 1)
