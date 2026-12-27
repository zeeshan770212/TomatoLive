import logging
from collections.abc import Callable

from fastapi import APIRouter, Response

from app.infrastructure.database import check_database
from app.infrastructure.redis import check_redis

router = APIRouter(prefix="/health", tags=["health"])
logger = logging.getLogger(__name__)


@router.get("/live", summary="Process is running")
@router.head("/live", include_in_schema=False)
def live() -> dict[str, str]:
    return {"status": "ok"}


@router.head("/ready", include_in_schema=False)
@router.get(
    "/ready",
    summary="Process can reach PostgreSQL and Redis",
    responses={503: {"description": "A dependency is unavailable"}},
)
def ready(response: Response) -> dict[str, object]:
    checks = {"database": _check(check_database), "redis": _check(check_redis)}
    healthy = all(checks.values())
    if not healthy:
        response.status_code = 503
    return {
        "status": "ok" if healthy else "unavailable",
        "checks": {name: "ok" if up else "unavailable" for name, up in checks.items()},
    }


def _check(probe: Callable[[], None]) -> bool:
    try:
        probe()
    except Exception as exc:  # any failure means "not ready"
        # Only the type: driver messages can contain hosts and user names.
        logger.warning(
            "health.check_failed",
            extra={"probe": probe.__name__, "error_type": type(exc).__name__},
        )
        return False
    return True
