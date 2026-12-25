import uuid

from sqlalchemy import func, select

from app.config import get_settings
from app.errors import ForbiddenError
from app.infrastructure.database import transaction
from app.infrastructure.limits import allow
from app.infrastructure.redis import auth_active_key, get_redis
from app.models import AuthSession, Rider, User
from app.modules.auth.dependencies import per_minute
from app.modules.auth.security import TokenClaims

CACHE_SECONDS = 30
_DISABLED = "0"


def rider_id_for(claims: TokenClaims) -> uuid.UUID:
    """The caller's rider profile, read from PostgreSQL at most every 30 seconds.

    Other endpoints query the account on each request. Pings are by far the most frequent
    call, so they accept that a rider who was disabled or signed out can keep sending them for up
    to 30 seconds.
    """
    if claims.role != "RIDER":
        raise ForbiddenError("Your role may not perform this action")
    limit = get_settings().rate_limit_location_per_minute
    allow("location", claims.user_id, per_minute(claims, limit))
    key = auth_active_key(claims.user_id, claims.session_id)
    cached = get_redis().get(key)
    if cached is None:
        with transaction() as session:
            query = (
                select(Rider.id)
                .join(User, User.id == Rider.user_id)
                .where(
                    User.id == claims.user_id,
                    User.is_active,
                    User.role == "RIDER",
                    Rider.is_enabled,
                )
            )
            if claims.session_id:
                query = query.where(
                    select(AuthSession.id)
                    .where(
                        AuthSession.id == claims.session_id,
                        AuthSession.user_id == claims.user_id,
                        AuthSession.revoked_at.is_(None),
                        AuthSession.expires_at > func.now(),
                    )
                    .exists()
                )
            rider_id = session.scalar(query)
        cached = str(rider_id) if rider_id else _DISABLED
        get_redis().set(key, cached, ex=CACHE_SECONDS)
    if cached == _DISABLED:
        raise ForbiddenError("This rider account is not active")
    return uuid.UUID(str(cached))
