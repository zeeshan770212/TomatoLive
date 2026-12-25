"""Who is calling, and which roles a route admits. Ownership is checked by each service."""

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select

from app.errors import ForbiddenError
from app.infrastructure.database import transaction
from app.models import Restaurant, Rider, User
from app.modules.auth.security import TokenClaims, read_token, unauthorized

_bearer = HTTPBearer(auto_error=False, description="Access token from login or `/api/eval/actors`")


@dataclass(frozen=True)
class Principal:
    user_id: uuid.UUID
    role: str
    restaurant_id: uuid.UUID | None = None
    rider_id: uuid.UUID | None = None


def current_claims(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> TokenClaims:
    """A valid token only. The caller must still check that the account is active."""
    if credentials is None:
        raise unauthorized("A bearer access token is required")
    return read_token(credentials.credentials)


CurrentClaims = Annotated[TokenClaims, Depends(current_claims)]


def current_principal(claims: CurrentClaims) -> Principal:
    # The connection is released before the endpoint runs and opens its own transaction.
    with transaction() as session:
        row = session.execute(
            select(User.role, User.is_active, Restaurant.id, Rider.id)
            .outerjoin(Restaurant, Restaurant.user_id == User.id)
            .outerjoin(Rider, Rider.user_id == User.id)
            .where(User.id == claims.user_id)
        ).one_or_none()
    # A token issued before a role change must not keep the old role.
    if row is None or not row[1] or row[0] != claims.role:
        raise unauthorized("The account is not active")
    return Principal(claims.user_id, row[0], restaurant_id=row[2], rider_id=row[3])


def require(*roles: str) -> Callable[[Principal], Principal]:
    def check(principal: Annotated[Principal, Depends(current_principal)]) -> Principal:
        if principal.role not in roles:
            raise ForbiddenError("Your role may not perform this action")
        return principal

    return check


CurrentUser = Annotated[Principal, Depends(current_principal)]
CurrentCustomer = Annotated[Principal, Depends(require("CUSTOMER"))]
