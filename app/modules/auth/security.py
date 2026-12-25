"""Password hashing, tokens, and encryption of stored secrets."""

import base64
import hashlib
import hmac
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from cryptography.fernet import Fernet

from app.config import get_settings
from app.errors import UnauthorizedError
from app.models import ROLES

_hasher = PasswordHasher()  # Argon2id
# Verified when the account does not exist, so response time does not reveal that.
_DUMMY_HASH = _hasher.hash("no-such-account")
_TWO_STEP = "staff-two-step"


@dataclass(frozen=True)
class TokenClaims:
    user_id: uuid.UUID
    role: str
    expires_at: int  # Unix seconds
    session_id: uuid.UUID | None = None  # only the evaluation hook's tokens have none


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    try:
        return _hasher.verify(password_hash or _DUMMY_HASH, password) and password_hash is not None
    except (VerificationError, InvalidHashError):
        return False


def keyed_hash(value: str) -> str:
    """For codes and refresh tokens. The key makes a stolen table useless for guessing codes."""
    return hmac.new(_jwt_secret().encode(), value.encode(), hashlib.sha256).hexdigest()


def _jwt_secret() -> str:
    return get_settings().jwt_secret_key.get_secret_value()


def _encode(claims: dict[str, Any], expires_in: timedelta) -> str:
    now = datetime.now(UTC)
    return jwt.encode(
        claims | {"iat": now, "exp": now + expires_in},
        _jwt_secret(),
        algorithm=get_settings().jwt_algorithm,
    )


def create_token(
    user_id: uuid.UUID, role: str, expires_in: timedelta, session_id: uuid.UUID | None = None
) -> str:
    claims = {"sub": str(user_id), "role": role}
    if session_id:
        claims["sid"] = str(session_id)
    return _encode(claims, expires_in)


def read_token(token: str) -> TokenClaims:
    settings = get_settings()
    try:
        # A two-step token has an audience, which this call refuses.
        claims = jwt.decode(
            token,
            _jwt_secret(),
            algorithms=[settings.jwt_algorithm],
            options={"require": ["sub", "role", "iat", "exp"]},
        )
        user_id = uuid.UUID(claims["sub"])
        session_id = uuid.UUID(claims["sid"]) if "sid" in claims else None
    except (jwt.InvalidTokenError, ValueError, TypeError, AttributeError) as exc:
        raise unauthorized("The access token is invalid or has expired") from exc
    if claims["role"] not in ROLES or (session_id is None and settings.app_env == "production"):
        raise unauthorized("The access token is invalid or has expired")
    return TokenClaims(user_id, claims["role"], claims["exp"], session_id)


def create_two_step_token(user_id: uuid.UUID, new_secret: str | None) -> str:
    """Proves that the password was right. A new authenticator secret travels in it, encrypted,
    until the first code shows that the app has it."""
    claims = {"sub": str(user_id), "aud": _TWO_STEP}
    if new_secret:
        claims["new"] = encrypt(new_secret)
    return _encode(claims, timedelta(minutes=5))


def read_two_step_token(token: str) -> tuple[uuid.UUID, str | None]:
    try:
        claims = jwt.decode(
            token,
            _jwt_secret(),
            algorithms=[get_settings().jwt_algorithm],
            audience=_TWO_STEP,
            options={"require": ["sub", "aud", "exp"]},
        )
    except jwt.InvalidTokenError as exc:
        raise UnauthorizedError("This sign-in took too long. Start again.") from exc
    return uuid.UUID(claims["sub"]), claims.get("new")


def _cipher() -> Fernet:
    key = get_settings().data_encryption_key
    material = key.get_secret_value() if key else _jwt_secret()
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(f"data:{material}".encode()).digest()))


def encrypt(value: str) -> str:
    return _cipher().encrypt(value.encode()).decode()


def decrypt(value: str) -> str:
    return _cipher().decrypt(value.encode()).decode()


def unauthorized(message: str) -> UnauthorizedError:
    return UnauthorizedError(message, headers={"WWW-Authenticate": "Bearer"})
