"""Who is calling, and which roles a route admits. Ownership is checked by each service."""

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Query, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import and_, func, select

from app.config import get_settings
from app.errors import ForbiddenError
from app.infrastructure.database import transaction
from app.infrastructure.limits import EVALUATION_FACTOR, allow
from app.models import AuthSession, Restaurant, Rider, User
from app.modules.auth.security import TokenClaims, read_token, unauthorized

_bearer = HTTPBearer(auto_error=False, description="Access token from login or `/api/eval/actors`")
# Each level may do everything the ones before it may.
STAFF_LEVELS = ("SUPPORT", "OPERATIONS", "SUPER_ADMIN")


@dataclass(frozen=True)
class Principal:
    user_id: uuid.UUID
    role: str
    restaurant_id: uuid.UUID | None = None
    rider_id: uuid.UUID | None = None
    staff_role: str | None = None
    session_id: uuid.UUID | None = None

    def is_staff(self, level: str) -> bool:
        return (
            self.role == "ADMIN"
            and self.staff_role is not None
            and STAFF_LEVELS.index(self.staff_role) >= STAFF_LEVELS.index(level)
        )


def current_claims(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> TokenClaims:
    """A valid token only. The caller must still check that the account is active."""
    if credentials is None:
        raise unauthorized("A bearer access token is required")
    return read_token(credentials.credentials)


CurrentClaims = Annotated[TokenClaims, Depends(current_claims)]


def per_minute(claims: TokenClaims, limit: int) -> int:
    return limit if claims.session_id else limit * EVALUATION_FACTOR


def current_principal(claims: CurrentClaims) -> Principal:
    allow("user", claims.user_id, per_minute(claims, get_settings().rate_limit_user_per_minute))
    # The connection is released before the endpoint runs and opens its own transaction.
    with transaction() as session:
        row = session.execute(
            select(
                User.role, User.is_active, User.staff_role, Restaurant.id, Rider.id, AuthSession.id
            )
            .outerjoin(Restaurant, Restaurant.user_id == User.id)
            .outerjoin(Rider, Rider.user_id == User.id)
            .outerjoin(
                AuthSession,
                and_(
                    AuthSession.id == claims.session_id,
                    AuthSession.user_id == User.id,
                    AuthSession.revoked_at.is_(None),
                    AuthSession.expires_at > func.now(),
                ),
            )
            .where(User.id == claims.user_id)
        ).one_or_none()
    # A token issued before a role change must not keep the old role.
    if row is None or not row[1] or row[0] != claims.role:
        raise unauthorized("The account is not active")
    if claims.session_id and row[5] is None:
        raise unauthorized("This session has ended")
    return Principal(claims.user_id, row[0], row[3], row[4], row[2], claims.session_id)


def require(*roles: str) -> Callable[[Principal], Principal]:
    def check(principal: Annotated[Principal, Depends(current_principal)]) -> Principal:
        if principal.role not in roles:
            raise ForbiddenError("Your role may not perform this action")
        return principal

    return check


def require_staff(level: str) -> Callable[[Principal], Principal]:
    def check(principal: Annotated[Principal, Depends(current_principal)]) -> Principal:
        if not principal.is_staff(level):
            raise ForbiddenError("Your role may not perform this action")
        return principal

    return check


def visitor(request: Request) -> Principal | None:
    """For pages anyone may open: who is calling, if they say so."""
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() == "bearer" and token:
        return current_principal(read_token(token))
    address = request.client.host if request.client else "unknown"
    allow("visitor", address, get_settings().rate_limit_user_per_minute)
    return None


def stream_principal(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    token: Annotated[
        str | None,
        Query(description="For `EventSource`, which cannot send headers. Evaluation tokens only"),
    ] = None,
) -> tuple[Principal, TokenClaims]:
    """Who is following a stream. Addresses end up in logs and history, so the token of a real
    session is accepted only in the header."""
    if credentials is None and token:
        claims = read_token(token)
        if claims.session_id:
            raise unauthorized("Send this token in the Authorization header")
    else:
        claims = current_claims(credentials)
    return current_principal(claims), claims


Visitor = Annotated[Principal | None, Depends(visitor)]
CurrentUser = Annotated[Principal, Depends(current_principal)]
StreamUser = Annotated[tuple[Principal, TokenClaims], Depends(stream_principal)]
CurrentCustomer = Annotated[Principal, Depends(require("CUSTOMER"))]
