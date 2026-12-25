import uuid

from sqlalchemy import select

from app.errors import ForbiddenError
from app.infrastructure.database import transaction
from app.infrastructure.redis import auth_active_key, get_redis
from app.models import Rider, User
from app.modules.auth.security import TokenClaims

CACHE_SECONDS = 30
_DISABLED = "0"


def rider_id_for(claims: TokenClaims) -> uuid.UUID:
    """The caller's rider profile, read from PostgreSQL at most every 30 seconds.

    Other endpoints query the account on each request. Pings are by far the most frequent
    call, so they accept that a disabled rider can keep sending them for up to 30 seconds.
    """
    if claims.role != "RIDER":
        raise ForbiddenError("Your role may not perform this action")
    key = auth_active_key(claims.user_id)
    cached = get_redis().get(key)
    if cached is None:
        with transaction() as session:
            rider_id = session.scalar(
                select(Rider.id)
                .join(User, User.id == Rider.user_id)
                .where(
                    User.id == claims.user_id,
                    User.is_active,
                    User.role == "RIDER",
                    Rider.is_enabled,
                )
            )
        cached = str(rider_id) if rider_id else _DISABLED
        get_redis().set(key, cached, ex=CACHE_SECONDS)
    if cached == _DISABLED:
        raise ForbiddenError("This rider account is not active")
    return uuid.UUID(str(cached))
