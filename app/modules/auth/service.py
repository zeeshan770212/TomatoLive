import uuid
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.config import get_settings
from app.errors import ConflictError, UnauthorizedError
from app.infrastructure.database import transaction
from app.models import User
from app.modules.auth.schemas import AuthUser, TokenResponse
from app.modules.auth.security import create_token, hash_password, verify_password


def create_user(email: str, password: str, role: str) -> uuid.UUID:
    password_hash = hash_password(password)  # slow on purpose, so done before the transaction
    with transaction() as session:
        user_id = session.scalar(
            insert(User)
            .values(email=email, password_hash=password_hash, role=role)
            .on_conflict_do_nothing()
            .returning(User.id)
        )
    if user_id is None:
        raise ConflictError("This email is already registered", code="EMAIL_ALREADY_REGISTERED")
    return user_id


def register_customer(email: str, password: str) -> TokenResponse:
    return _issue(create_user(email, password, "CUSTOMER"), "CUSTOMER")


def login(email: str, password: str) -> TokenResponse:
    with transaction() as session:
        user = session.scalar(select(User).where(func.lower(User.email) == email))
    # Always verify, and give one answer for every failure, so accounts cannot be probed.
    valid = verify_password(password, user.password_hash if user else None)
    if user is None or not valid or not user.is_active:
        raise UnauthorizedError("Email or password is incorrect")
    return _issue(user.id, user.role)


def _issue(user_id: uuid.UUID, role: str) -> TokenResponse:
    lifetime = timedelta(minutes=get_settings().jwt_access_token_expire_minutes)
    return TokenResponse(
        access_token=create_token(user_id, role, lifetime),
        expires_in=int(lifetime.total_seconds()),
        user=AuthUser(id=user_id, role=role),
    )
