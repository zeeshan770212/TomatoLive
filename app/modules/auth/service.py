import uuid
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.config import get_settings
from app.errors import ConflictError, UnauthorizedError
from app.infrastructure.database import transaction
from app.models import Restaurant, Rider, User
from app.modules.auth.dependencies import Principal
from app.modules.auth.schemas import (
    AuthUser,
    ProfileResponse,
    RestaurantProfile,
    SignUpRequest,
    TokenResponse,
)
from app.modules.auth.security import create_token, hash_password, verify_password

RIDER_CAPACITY = 2


def create_user(
    email: str, password: str, role: str, restaurant: RestaurantProfile | None = None
) -> uuid.UUID:
    password_hash = hash_password(password)  # slow on purpose, so done before the transaction
    with transaction() as session:
        user_id = session.scalar(
            insert(User)
            .values(email=email, password_hash=password_hash, role=role)
            .on_conflict_do_nothing()
            .returning(User.id)
        )
        # In the same transaction, so an account never exists without its profile.
        if user_id and restaurant:
            session.add(
                Restaurant(
                    user_id=user_id,
                    name=restaurant.name,
                    address_text=restaurant.address,
                    latitude=restaurant.lat,
                    longitude=restaurant.lng,
                )
            )
        elif user_id and role == "RIDER":
            session.add(Rider(user_id=user_id, capacity=RIDER_CAPACITY))
    if user_id is None:
        raise ConflictError("This email is already registered", code="EMAIL_ALREADY_REGISTERED")
    return user_id


def sign_up(request: SignUpRequest) -> TokenResponse:
    user_id = create_user(request.email, request.password, request.role, request.restaurant)
    return _issue(user_id, request.role)


def profile(principal: Principal) -> ProfileResponse:
    with transaction() as session:
        user = session.get_one(User, principal.user_id)
        restaurant = (
            session.get(Restaurant, principal.restaurant_id) if principal.restaurant_id else None
        )
    return ProfileResponse(
        id=user.id,
        role=user.role,
        email=user.email,
        restaurant_id=principal.restaurant_id,
        restaurant=RestaurantProfile(
            name=restaurant.name,
            address=restaurant.address_text,
            lat=restaurant.latitude,
            lng=restaurant.longitude,
        )
        if restaurant
        else None,
        rider_id=principal.rider_id,
    )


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
