from fastapi import APIRouter

from app.api.types import errors
from app.modules.auth import service
from app.modules.auth.schemas import LoginRequest, RegisterRequest, TokenResponse

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.post(
    "/register", status_code=201, summary="Register a customer account", responses=errors(409)
)
def register(body: RegisterRequest) -> TokenResponse:
    """Always creates a `CUSTOMER`. Other roles are provisioned by an operator."""
    return service.register_customer(body.email, body.password)


@router.post("/login", summary="Exchange credentials for an access token", responses=errors(401))
def login(body: LoginRequest) -> TokenResponse:
    return service.login(body.email, body.password)
