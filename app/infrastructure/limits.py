"""Request limits in Redis (Document 06, Section 21.1; Document 11, Section 6)."""

import logging
import math
import time

from redis.exceptions import RedisError

from app.config import get_settings
from app.errors import DependencyUnavailableError, RateLimitedError
from app.infrastructure.redis import get_redis, limit_key

logger = logging.getLogger(__name__)

# The evaluation harness may send a whole simulation through a few accounts.
EVALUATION_FACTOR = 10
_PAUSE_SECONDS = 5
_paused_until = 0.0  # so that a hanging Redis does not slow every request


def allow(scope: str, subject: object, per_minute: int) -> None:
    """Count one ordinary request. If Redis is down, requests are allowed."""
    global _paused_until
    if not get_settings().rate_limit_enabled or time.monotonic() < _paused_until:
        return
    try:
        _count(scope, subject, per_minute, 60)
    except RedisError as error:
        _paused_until = time.monotonic() + _PAUSE_SECONDS
        logger.error("rate_limit.unavailable", extra={"error_type": type(error).__name__})


def guard(scope: str, subject: object, limit: int, seconds: int) -> None:
    """Count one sign-in attempt. If Redis is down it is refused: guesses must be counted."""
    if not get_settings().rate_limit_enabled:
        return
    try:
        _count(scope, subject, limit, seconds)
    except RedisError as error:
        logger.error("rate_limit.unavailable", extra={"error_type": type(error).__name__})
        raise DependencyUnavailableError("Sign-in is briefly unavailable; try again") from error


def forgive(scope: str, subject: object, seconds: int) -> None:
    """Forget earlier attempts, after a successful one."""
    try:
        get_redis().delete(_key(scope, subject, seconds)[0])
    except RedisError as error:
        logger.error("rate_limit.unavailable", extra={"error_type": type(error).__name__})


def _key(scope: str, subject: object, seconds: int) -> tuple[str, int]:
    window, elapsed = divmod(int(time.time()), seconds)
    return limit_key(scope, subject, window), seconds - elapsed


def _count(scope: str, subject: object, limit: int, seconds: int) -> None:
    key, left = _key(scope, subject, seconds)
    pipe = get_redis().pipeline()
    pipe.incr(key)
    pipe.expire(key, seconds)
    if int(pipe.execute()[0]) > limit:
        wait = "a moment" if left < 90 else f"{math.ceil(left / 60)} minutes"
        raise RateLimitedError(
            f"Too many attempts. Try again in {wait}.", headers={"Retry-After": str(left)}
        )
