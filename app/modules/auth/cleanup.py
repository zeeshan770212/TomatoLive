"""Forgets sign-in records that no longer serve a purpose."""

from datetime import timedelta

from sqlalchemy import delete, func, or_

from app.infrastructure.database import transaction
from app.models import AuthCode, AuthSession

KEEP_CODES = timedelta(days=1)  # they hold the details of sign-ups nobody confirmed
KEEP_SESSIONS = timedelta(days=30)


def remove_stale() -> None:
    with transaction() as session:
        session.execute(delete(AuthCode).where(AuthCode.expires_at < func.now() - KEEP_CODES))
        limit = func.now() - KEEP_SESSIONS
        session.execute(
            delete(AuthSession).where(
                or_(AuthSession.revoked_at < limit, AuthSession.expires_at < limit)
            )
        )
