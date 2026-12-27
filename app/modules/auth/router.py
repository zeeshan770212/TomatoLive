import re
import uuid
from collections.abc import Callable
from typing import Annotated, Literal
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request, Response
from fastapi.responses import RedirectResponse

from app.api.types import errors
from app.config import get_settings
from app.errors import ForbiddenError, NotFoundError, UnauthorizedError
from app.infrastructure.database import transaction
from app.infrastructure.email import send_email
from app.infrastructure.limits import guard
from app.modules.auth import google, service, sessions
from app.modules.auth.dependencies import CurrentUser
from app.modules.auth.schemas import (
    ROLE_OF,
    CodeRequest,
    CodeSent,
    EmailRequest,
    LoginRequest,
    PartnerPortal,
    PartnerRegistration,
    PasswordChange,
    PasswordPortal,
    PortalRequest,
    ProfileChange,
    ProfileResponse,
    ResetRequest,
    SessionResponse,
    SessionsResponse,
    SignInOptions,
    TokenResponse,
    TwoStepNeeded,
    TwoStepRequest,
)
from app.modules.auth.sessions import SignedIn

router = APIRouter(prefix="/api/auth", tags=["auth"])
COOKIE_PATH = "/api/auth"


def count_address(request: Request) -> None:
    guard(
        "address",
        request.client.host if request.client else "unknown",
        get_settings().rate_limit_auth_per_minute,
        60,
    )


COUNTED = [Depends(count_address)]


def _cookie(role: str) -> str:
    return f"tomato_{role.lower()}"


def _needs_https(request: Request) -> bool:
    return request.url.hostname not in ("localhost", "127.0.0.1")


def _set_cookie(request: Request, response: Response, result: SignedIn) -> TokenResponse:
    if result.refresh_token:
        response.set_cookie(
            _cookie(result.tokens.user.role),
            result.refresh_token,
            max_age=result.max_age,
            path=COOKIE_PATH,
            httponly=True,
            samesite="strict",
            secure=_needs_https(request),
        )
    response.headers["Cache-Control"] = "no-store"
    return result.tokens


def signs_in(request: Request, response: Response) -> Callable[[SignedIn], TokenResponse]:
    """Turns a new session into a reply: the refresh token in a cookie, the rest in the body."""
    return lambda result: _set_cookie(request, response, result)


Finish = Annotated[Callable[[SignedIn], TokenResponse], Depends(signs_in)]


def _device(request: Request) -> str | None:
    return request.headers.get("user-agent")


Device = Annotated[str | None, Depends(_device)]


def _send(tasks: BackgroundTasks, email: service.Email | None) -> None:
    if email:
        tasks.add_task(send_email, email.to, email.subject, email.body)


@router.post(
    "/customer/code",
    status_code=202,
    summary="Email a sign-in code to a customer",
    dependencies=COUNTED,
    responses=errors(429, 503),
)
def customer_code(body: EmailRequest, tasks: BackgroundTasks) -> CodeSent:
    """Works for new and returning customers alike; there is no password."""
    request_id, email = service.send_customer_code(body.email)
    _send(tasks, email)
    return CodeSent(request_id=request_id)


@router.post(
    "/customer/verify",
    summary="Sign a customer in with the emailed code",
    dependencies=COUNTED,
    responses=errors(400, 403, 429, 503),
)
def customer_verify(body: CodeRequest, finish: Finish, device: Device) -> TokenResponse:
    """The first sign-in creates the account."""
    return finish(service.customer_sign_in(body.request_id, body.code, device))


GOOGLE_PATH = "/api/auth/google"
GOOGLE_COOKIE = "tomato_google"
DOORS = {"customer": "/login", "restaurant": "/restaurant", "rider": "/rider"}


@router.get("/options", summary="Which ways to sign in are switched on")
def sign_in_options() -> SignInOptions:
    return SignInOptions(google=google.is_enabled())


@router.get(
    "/google/start",
    status_code=303,
    summary="Go to Google to sign in",
    response_class=RedirectResponse,
    dependencies=COUNTED,
    responses=errors(404, 429),
)
def google_start(
    portal: Literal["customer", "restaurant", "rider"],
    request: Request,
    next: Annotated[str, Query(max_length=300, description="A page of this site")] = "/",
) -> RedirectResponse:
    """Open this as a page, not with a script. Staff cannot use it: they need two steps."""
    if not google.is_enabled():
        raise NotFoundError("Sign-in with Google is not switched on")
    # Never another site, whatever the link said.
    page = next if re.fullmatch(r"/(?![/\\])[^\x00-\x20\\]*", next) else "/"
    try:
        url, cookie = google.begin(portal, page)
    except (httpx.HTTPError, ValueError, KeyError):
        return _to_door(portal, page, "failed")
    response = RedirectResponse(url, 303)
    response.set_cookie(
        GOOGLE_COOKIE,
        cookie,
        max_age=google.ATTEMPT_SECONDS,
        path=GOOGLE_PATH,
        httponly=True,
        samesite="lax",  # the browser comes back from another site
        secure=_needs_https(request),
    )
    return response


@router.get(
    "/google/callback",
    status_code=303,
    summary="Where Google sends the browser back to",
    response_class=RedirectResponse,
    dependencies=COUNTED,
    responses=errors(429),
)
def google_callback(
    request: Request, device: Device, state: str = "", code: str = "", error: str = ""
) -> RedirectResponse:
    """Signs in and returns to the page the person came from. The first time opens the account."""
    attempt = google.read_attempt(request.cookies.get(GOOGLE_COOKIE))
    if attempt is None:
        response = _to_door("customer", "/", "expired")
    elif error or not code:
        response = _to_door(attempt.portal, attempt.next, "cancelled")
    else:
        try:
            person = google.finish(attempt, state, code)
            result = service.google_sign_in(ROLE_OF[attempt.portal], person, device)
        except google.SignInProblem as problem:
            response = _to_door(attempt.portal, attempt.next, problem.reason)
        else:
            response = _to_door(attempt.portal, attempt.next)
            _set_cookie(request, response, result)
    response.delete_cookie(GOOGLE_COOKIE, path=GOOGLE_PATH)
    return response


def _to_door(portal: str, page: str, problem: str | None = None) -> RedirectResponse:
    query = ({"next": page} if portal == "customer" else {}) | (
        {"problem": problem} if problem else {}
    )
    url = DOORS[portal] + (f"?{urlencode(query)}" if query else "")
    # Tells the page to pick up its new session; the token itself stays in the cookie.
    return RedirectResponse(url if problem else f"{url}#signed-in", 303)


@router.post(
    "/staff/login",
    summary="Check a staff password",
    dependencies=COUNTED,
    responses=errors(401, 429, 503),
)
def staff_login(body: LoginRequest) -> TwoStepNeeded:
    """Signs nobody in yet. Follow with `/api/auth/staff/two-step`."""
    return service.staff_sign_in(body.email, body.password)


@router.post(
    "/staff/two-step",
    summary="Finish a staff sign-in with an authenticator code",
    dependencies=COUNTED,
    responses=errors(401, 429, 503),
)
def staff_two_step(body: TwoStepRequest, finish: Finish, device: Device) -> TokenResponse:
    return finish(service.staff_two_step(body.two_step_token, body.code, device))


@router.post(
    "/{portal}/register",
    status_code=202,
    summary="Open a restaurant or rider account",
    dependencies=COUNTED,
    responses=errors(429, 503),
)
def register(portal: PartnerPortal, body: PartnerRegistration, tasks: BackgroundTasks) -> CodeSent:
    """Emails a code. The account exists once the code is confirmed."""
    request_id, email = service.register_partner(ROLE_OF[portal], body)
    _send(tasks, email)
    return CodeSent(request_id=request_id)


@router.post(
    "/{portal}/confirm",
    summary="Confirm the email address and sign in",
    dependencies=COUNTED,
    responses=errors(400, 429, 503),
)
def confirm(
    portal: PartnerPortal, body: CodeRequest, finish: Finish, device: Device
) -> TokenResponse:
    return finish(service.confirm_partner(ROLE_OF[portal], body.request_id, body.code, device))


@router.post(
    "/{portal}/login",
    summary="Sign a restaurant or rider in",
    dependencies=COUNTED,
    responses=errors(401, 429, 503),
)
def login(
    portal: PartnerPortal, body: LoginRequest, finish: Finish, device: Device
) -> TokenResponse:
    """A rider can be signed in on one device; the previous one is signed out."""
    return finish(service.partner_sign_in(ROLE_OF[portal], body.email, body.password, device))


@router.post(
    "/{portal}/forgot-password",
    status_code=202,
    summary="Email a code for choosing a new password",
    dependencies=COUNTED,
    responses=errors(429, 503),
)
def forgot_password(portal: PasswordPortal, body: EmailRequest, tasks: BackgroundTasks) -> CodeSent:
    request_id, email = service.send_reset_code(ROLE_OF[portal], body.email)
    _send(tasks, email)
    return CodeSent(request_id=request_id)


@router.post(
    "/{portal}/reset-password",
    status_code=204,
    summary="Choose a new password with the emailed code",
    dependencies=COUNTED,
    responses=errors(400, 429, 503),
)
def reset_password(portal: PasswordPortal, body: ResetRequest) -> None:
    """Signs every device out."""
    service.reset_password(ROLE_OF[portal], body.request_id, body.code, body.password)


@router.post("/refresh", summary="Get a new access token", responses=errors(401))
def refresh(body: PortalRequest, request: Request, finish: Finish) -> TokenResponse:
    """Uses the `HttpOnly` cookie set at sign-in. Each door has its own cookie."""
    role = ROLE_OF[body.portal]
    return finish(sessions.refresh(request.cookies.get(_cookie(role)), role))


@router.post("/logout", status_code=204, summary="Sign this device out")
def logout(body: PortalRequest, request: Request, response: Response) -> None:
    name = _cookie(ROLE_OF[body.portal])
    sessions.close_by_cookie(request.cookies.get(name))
    response.delete_cookie(name, path=COOKIE_PATH)


@router.get("/me", summary="Who am I", responses=errors(401))
def me(user: CurrentUser) -> ProfileResponse:
    return service.profile(user)


@router.patch("/me", summary="Change my name or phone", responses=errors(401))
def change_me(body: ProfileChange, user: CurrentUser) -> ProfileResponse:
    return service.change_profile(user, body)


@router.post(
    "/change-password",
    status_code=204,
    summary="Change my password",
    responses=errors(400, 401, 403, 429),
)
def change_password(body: PasswordChange, user: CurrentUser) -> None:
    """Signs every other device out."""
    if user.role == "CUSTOMER":
        raise ForbiddenError("Customers sign in with a code and have no password")
    service.change_password(user, body.current_password, body.new_password)


@router.get("/sessions", summary="Devices signed in to my account", responses=errors(401))
def list_sessions(user: CurrentUser) -> SessionsResponse:
    return SessionsResponse(
        sessions=[
            SessionResponse(
                id=row.id,
                device=row.device,
                signed_in_at=row.created_at,
                last_used_at=row.last_used_at,
                current=row.id == user.session_id,
            )
            for row in sessions.open_sessions(user.user_id)
        ]
    )


@router.post(
    "/sessions/close-others",
    status_code=204,
    summary="Sign every other device out",
    responses=errors(401),
)
def close_others(user: CurrentUser) -> None:
    if user.session_id is None:
        raise UnauthorizedError("This token does not belong to a session")
    with transaction() as session:
        sessions.close_all(session, user.user_id, keep=user.session_id)


@router.delete(
    "/sessions/{session_id}",
    status_code=204,
    summary="Sign one device out",
    responses=errors(401, 404),
)
def close_session(session_id: uuid.UUID, user: CurrentUser) -> None:
    if not sessions.close(user.user_id, session_id):
        raise NotFoundError("Session not found")
