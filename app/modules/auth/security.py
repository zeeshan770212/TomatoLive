"""Password hashing and access tokens."""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from app.config import get_settings
from app.errors import UnauthorizedError
from app.models import ROLES

_hasher = PasswordHasher()  # Argon2id
# Verified when the account does not exist, so response time does not reveal that.
_DUMMY_HASH = _hasher.hash("no-such-account")


@dataclass(frozen=True)
class TokenClaims:
    user_id: uuid.UUID
    role: str
    expires_at: int  # Unix seconds


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    try:
        return _hasher.verify(password_hash or _DUMMY_HASH, password) and password_hash is not None
    except (VerificationError, InvalidHashError):
        return False


def create_token(user_id: uuid.UUID, role: str, expires_in: timedelta) -> str:
    settings = get_settings()
    now = datetime.now(UTC)
    claims = {"sub": str(user_id), "role": role, "iat": now, "exp": now + expires_in}
    return jwt.encode(
        claims, settings.jwt_secret_key.get_secret_value(), algorithm=settings.jwt_algorithm
    )


def read_token(token: str) -> TokenClaims:
    settings = get_settings()
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret_key.get_secret_value(),
            algorithms=[settings.jwt_algorithm],
            options={"require": ["sub", "role", "iat", "exp"]},
        )
        user_id = uuid.UUID(claims["sub"])
    except (jwt.InvalidTokenError, ValueError) as exc:
        raise unauthorized("The access token is invalid or has expired") from exc
    if claims["role"] not in ROLES:
        raise unauthorized("The access token is invalid or has expired")
    return TokenClaims(user_id, claims["role"], claims["exp"])


def unauthorized(message: str) -> UnauthorizedError:
    return UnauthorizedError(message, headers={"WWW-Authenticate": "Bearer"})
