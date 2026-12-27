"""The separate ways in for customers, partners, and staff (Document 11)."""

import uuid
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.errors import BadRequestError, ForbiddenError, UnauthorizedError
from app.infrastructure.database import transaction
from app.infrastructure.limits import forgive, guard
from app.models import Restaurant, Rider, User
from app.modules.auth import codes, sessions, test_logins, two_step
from app.modules.auth.dependencies import Principal
from app.modules.auth.google import Person, SignInProblem
from app.modules.auth.schemas import (
    PartnerRegistration,
    ProfileChange,
    ProfileResponse,
    RestaurantProfile,
    TwoStepNeeded,
)
from app.modules.auth.security import (
    create_two_step_token,
    decrypt,
    hash_password,
    read_two_step_token,
    verify_password,
)
from app.modules.auth.sessions import SignedIn

WRONG_PASSWORD_LIMIT, WRONG_PASSWORD_WINDOW = 10, 15 * 60
IGNORE = "If this was not you, ignore this email. Never share the code: we will not ask for it."


@dataclass(frozen=True)
class Email:
    to: str
    subject: str
    body: str


def _find(session: Session, email: str, role: str) -> User | None:
    return session.scalar(select(User).where(func.lower(User.email) == email, User.role == role))


# --- Customers: a code each time, no password


def send_customer_code(email: str) -> tuple[uuid.UUID, Email | None]:
    if test_logins.is_customer(email):
        code = test_logins.CUSTOMER_CODE
        return codes.issue("SIGN_IN", "CUSTOMER", email, {}, code)[0], None
    codes.count_request("CUSTOMER", email)
    request_id, code = codes.issue("SIGN_IN", "CUSTOMER", email, {})
    body = f"Your Tomato Live code is {code}. It works for 10 minutes.\n\n{IGNORE}"
    return request_id, Email(email, f"{code} is your Tomato Live code", body)


def customer_sign_in(request_id: uuid.UUID, code: str, device: str | None) -> SignedIn:
    confirmed = codes.redeem(request_id, code, "SIGN_IN", "CUSTOMER")
    with transaction() as session:
        session.execute(
            insert(User).values(email=confirmed.email, role="CUSTOMER").on_conflict_do_nothing()
        )
        user = _find(session, confirmed.email, "CUSTOMER")
        assert user is not None
        _refuse_blocked(user)
        return sessions.start(session, user, device)


# --- Everyone but staff: Google


def google_sign_in(role: str, person: Person, device: str | None) -> SignedIn:
    """Finds the account by Google's ID, else by the address, else opens one."""
    with transaction() as session:
        by_google = select(User).where(User.google_subject == person.subject, User.role == role)
        user = session.scalar(by_google.with_for_update())
        if user is None:
            if not person.email_is_theirs:
                raise SignInProblem("email")
            session.execute(
                insert(User)
                .values(email=person.email, role=role, google_subject=person.subject)
                .on_conflict_do_nothing()
            )
            user = _find(session, person.email, role)
            if user is None:
                raise SignInProblem("failed")
            session.refresh(user, with_for_update=True)
            if user.google_subject not in (None, person.subject):
                raise SignInProblem("taken")
            user.google_subject = person.subject
        if not user.is_active:
            raise SignInProblem("blocked")
        user.full_name = user.full_name or person.name
        return sessions.start(session, user, device)


# --- Restaurants and riders: a password, and a confirmed email


def register_partner(role: str, body: PartnerRegistration) -> tuple[uuid.UUID, Email]:
    """Creates nothing yet. The account, with this password, appears once the code comes back
    together with this request's ID."""
    codes.count_request(role, body.email)
    password_hash = hash_password(body.password)  # always, so timing reveals nothing
    with transaction() as session:
        exists = _find(session, body.email, role) is not None
    if exists:
        text = (
            f"Someone tried to open a {role.lower()} account with this email, but you already "
            "have one. Sign in as usual, or reset your password if you forgot it."
        )
        return uuid.uuid4(), Email(body.email, "You already have an account", text)
    request_id, code = codes.issue(
        "REGISTER",
        role,
        body.email,
        {"password_hash": password_hash, "name": body.name, "phone": body.phone},
    )
    text = f"Your code is {code}. Enter it to confirm your {role.lower()} account.\n\n{IGNORE}"
    return request_id, Email(body.email, f"{code} confirms your Tomato Live account", text)


def confirm_partner(role: str, request_id: uuid.UUID, code: str, device: str | None) -> SignedIn:
    confirmed = codes.redeem(request_id, code, "REGISTER", role)
    with transaction() as session:
        user_id = session.scalar(
            insert(User)
            .values(
                email=confirmed.email,
                role=role,
                password_hash=confirmed.details["password_hash"],
                full_name=confirmed.details["name"],
                phone=confirmed.details["phone"],
            )
            .on_conflict_do_nothing()
            .returning(User.id)
        )
        if user_id is None:  # confirmed twice, from two sign-up attempts
            raise BadRequestError("This account already exists. Sign in instead.")
        return sessions.start(session, session.get_one(User, user_id), device)


def partner_sign_in(role: str, email: str, password: str, device: str | None) -> SignedIn:
    user_id = _check_password(role, email, password)
    with transaction() as session:
        return sessions.start(session, session.get_one(User, user_id), device)


def _check_password(role: str, email: str, password: str) -> uuid.UUID:
    subject = f"{role}:{email}"
    guard("password", subject, WRONG_PASSWORD_LIMIT, WRONG_PASSWORD_WINDOW)
    with transaction() as session:
        user = _find(session, email, role)
    # Always verify, and give one answer for every failure, so accounts cannot be probed.
    valid = verify_password(password, user.password_hash if user else None)
    if user is None or not valid or not user.is_active:
        raise UnauthorizedError("Email or password is incorrect")
    forgive("password", subject, WRONG_PASSWORD_WINDOW)
    return user.id


# --- Staff: a password, then the authenticator app


def staff_sign_in(email: str, password: str) -> TwoStepNeeded:
    user_id = _check_password("ADMIN", email, password)
    with transaction() as session:
        linked = session.get_one(User, user_id).totp_secret is not None
    if linked:
        return TwoStepNeeded(two_step_token=create_two_step_token(user_id, None))
    secret = two_step.new_secret()
    return TwoStepNeeded(
        two_step_token=create_two_step_token(user_id, secret),
        setup_key=secret,
        setup_link=two_step.setup_link(secret, email),
    )


def staff_two_step(token: str, code: str, device: str | None) -> SignedIn:
    user_id, offered = read_two_step_token(token)
    guard("two-step", user_id, WRONG_PASSWORD_LIMIT, WRONG_PASSWORD_WINDOW)
    with transaction() as session:
        user = session.get(User, user_id, with_for_update=True)
        stored = (user.totp_secret or offered) if user else None
        if user is None or stored is None or not user.is_active:
            raise UnauthorizedError("Start the sign-in again")
        step = two_step.matching_step(decrypt(stored), code, user.totp_last_step)
        if step is None:
            raise UnauthorizedError(
                "That code is not right. Wait for the next one and try again.", code="CODE_INVALID"
            )
        user.totp_secret, user.totp_last_step = stored, step
        return sessions.start(session, user, device)


# --- Passwords


def send_reset_code(role: str, email: str) -> tuple[uuid.UUID, Email | None]:
    codes.count_request(role, email)
    with transaction() as session:
        user = _find(session, email, role)
    if user is None or not user.is_active:
        return uuid.uuid4(), None
    request_id, code = codes.issue("RESET_PASSWORD", role, email, {})
    text = f"Your code is {code}. Enter it to choose a new password.\n\n{IGNORE}"
    return request_id, Email(email, f"{code} resets your Tomato Live password", text)


def reset_password(role: str, request_id: uuid.UUID, code: str, password: str) -> None:
    password_hash = hash_password(password)
    confirmed = codes.redeem(request_id, code, "RESET_PASSWORD", role)
    with transaction() as session:
        user = _find(session, confirmed.email, role)
        if user is None:
            raise BadRequestError("This account no longer exists")
        user.password_hash = password_hash
        sessions.close_all(session, user.id)
    forgive("password", f"{role}:{confirmed.email}", WRONG_PASSWORD_WINDOW)


def change_password(principal: Principal, current: str, new: str) -> None:
    guard("password", principal.user_id, WRONG_PASSWORD_LIMIT, WRONG_PASSWORD_WINDOW)
    with transaction() as session:
        stored = session.get_one(User, principal.user_id).password_hash
    if not verify_password(current, stored):
        raise BadRequestError("Your current password is not right", code="WRONG_PASSWORD")
    password_hash = hash_password(new)
    with transaction() as session:
        session.get_one(User, principal.user_id).password_hash = password_hash
        sessions.close_all(session, principal.user_id, keep=principal.session_id)


# --- Own profile


def profile(principal: Principal) -> ProfileResponse:
    with transaction() as session:
        user = session.get_one(User, principal.user_id)
        restaurant = (
            session.get(Restaurant, principal.restaurant_id) if principal.restaurant_id else None
        )
        rider = session.get(Rider, principal.rider_id) if principal.rider_id else None
    business = restaurant or rider
    return ProfileResponse.model_validate(
        {
            "id": user.id,
            "role": user.role,
            "staff_role": user.staff_role,
            "name": user.full_name,
            "email": user.email,
            "phone": user.phone,
            "restaurant_id": principal.restaurant_id,
            "restaurant": RestaurantProfile(
                name=restaurant.name,
                address=restaurant.address_text,
                lat=restaurant.latitude,
                lng=restaurant.longitude,
            )
            if restaurant
            else None,
            "rider_id": principal.rider_id,
            "approval_status": business.approval_status if business else None,
            "review_note": business.review_note if business else None,
            "has_password": user.password_hash is not None,
            "has_google": user.google_subject is not None,
        }
    )


def change_profile(principal: Principal, change: ProfileChange) -> ProfileResponse:
    with transaction() as session:
        user = session.get_one(User, principal.user_id)
        if change.name is not None:
            user.full_name = change.name
        if change.phone is not None:
            user.phone = change.phone
    return profile(principal)


def _refuse_blocked(user: User) -> None:
    if not user.is_active:
        raise ForbiddenError("This account is blocked. Contact support.", code="ACCOUNT_BLOCKED")
