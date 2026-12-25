"""Signed-in devices (Document 11, Section 4)."""

import hmac
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.errors import UnauthorizedError
from app.infrastructure.database import transaction
from app.models import AuthSession, User
from app.modules.auth.schemas import AuthUser, TokenResponse
from app.modules.auth.security import create_token, keyed_hash

STAFF_IDLE = timedelta(hours=12)
# Two tabs may refresh with the same token at the same moment.
OVERLAP = timedelta(seconds=30)


@dataclass(frozen=True)
class SignedIn:
    tokens: TokenResponse
    refresh_token: str | None  # None: the browser already has a newer one
    max_age: int


def idle_limit(role: str) -> timedelta:
    if role == "ADMIN":
        return STAFF_IDLE
    return timedelta(days=get_settings().refresh_token_expire_days)


def start(session: Session, user: User, device: str | None) -> SignedIn:
    if user.role == "RIDER":
        close_all(session, user.id)  # one phone at a time: a rider is in one place
    secret = secrets.token_urlsafe(32)
    row = AuthSession(
        user_id=user.id,
        token_hash=keyed_hash(secret),
        device=(device or "")[:200] or None,
        expires_at=_now(session) + idle_limit(user.role),
    )
    session.add(row)
    session.flush()
    return _signed_in(user, row, secret)


def refresh(cookie: str | None, role: str) -> SignedIn:
    session_id, _, secret = (cookie or "").partition(".")
    try:
        wanted = uuid.UUID(session_id)
    except ValueError:
        raise _ended() from None
    with transaction() as session:
        row = session.get(AuthSession, wanted, with_for_update=True)
        user = session.get(User, row.user_id) if row else None
        now = _now(session)
        usable = row and row.revoked_at is None and row.expires_at > now
        if row is None or user is None or not usable or not user.is_active or user.role != role:
            raise _ended()
        given = keyed_hash(secret)
        if hmac.compare_digest(given, row.token_hash):
            replacement = secrets.token_urlsafe(32)
            row.previous_token_hash, row.token_hash = row.token_hash, keyed_hash(replacement)
            row.last_used_at = now
            row.expires_at = now + idle_limit(role)
            return _signed_in(user, row, replacement)
        if (
            row.previous_token_hash
            and hmac.compare_digest(given, row.previous_token_hash)
            and now - row.last_used_at < OVERLAP
        ):
            return _signed_in(user, row, None)
        # An old token: someone else holds a copy. Close the session for both.
        row.revoked_at = now
    raise _ended()


def close_all(session: Session, user_id: uuid.UUID, keep: uuid.UUID | None = None) -> None:
    query = update(AuthSession).where(
        AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None)
    )
    if keep:
        query = query.where(AuthSession.id != keep)
    session.execute(query.values(revoked_at=func.clock_timestamp()))


def close(user_id: uuid.UUID, session_id: uuid.UUID) -> bool:
    with transaction() as session:
        row = session.get(AuthSession, session_id, with_for_update=True)
        if row is None or row.user_id != user_id or row.revoked_at:
            return False
        row.revoked_at = _now(session)
        return True


def close_by_cookie(cookie: str | None) -> None:
    session_id, _, secret = (cookie or "").partition(".")
    try:
        wanted = uuid.UUID(session_id)
    except ValueError:
        return
    with transaction() as session:
        row = session.get(AuthSession, wanted, with_for_update=True)
        known = (row.token_hash, row.previous_token_hash) if row else ()
        if row and keyed_hash(secret) in known and row.revoked_at is None:
            row.revoked_at = _now(session)


def open_sessions(user_id: uuid.UUID) -> list[AuthSession]:
    with transaction() as session:
        return list(
            session.scalars(
                select(AuthSession)
                .where(
                    AuthSession.user_id == user_id,
                    AuthSession.revoked_at.is_(None),
                    AuthSession.expires_at > func.now(),
                )
                .order_by(AuthSession.last_used_at.desc())
                .limit(50)
            )
        )


def _signed_in(user: User, row: AuthSession, secret: str | None) -> SignedIn:
    lifetime = timedelta(minutes=get_settings().jwt_access_token_expire_minutes)
    return SignedIn(
        TokenResponse(
            access_token=create_token(user.id, user.role, lifetime, row.id),
            expires_in=int(lifetime.total_seconds()),
            user=AuthUser(id=user.id, role=user.role),
        ),
        f"{row.id}.{secret}" if secret else None,
        int(idle_limit(user.role).total_seconds()),
    )


def _now(session: Session) -> datetime:
    now: datetime = session.scalars(select(func.clock_timestamp())).one()
    return now


def _ended() -> UnauthorizedError:
    return UnauthorizedError("Your session has ended. Sign in again.", code="SESSION_ENDED")
