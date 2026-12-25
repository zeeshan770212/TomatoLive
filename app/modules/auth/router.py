from fastapi import APIRouter

from app.api.types import errors
from app.modules.auth import service
from app.modules.auth.dependencies import CurrentUser
from app.modules.auth.schemas import LoginRequest, ProfileResponse, SignUpRequest, TokenResponse

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.post("/register", status_code=201, summary="Register an account", responses=errors(409))
def register(body: SignUpRequest) -> TokenResponse:
    """Creates a `CUSTOMER` unless `role` says otherwise. Admins are created by an operator."""
    return service.sign_up(body)


@router.get("/me", summary="Who am I", responses=errors(401))
def me(user: CurrentUser) -> ProfileResponse:
    return service.profile(user)


@router.post("/login", summary="Exchange credentials for an access token", responses=errors(401))
def login(body: LoginRequest) -> TokenResponse:
    return service.login(body.email, body.password)
