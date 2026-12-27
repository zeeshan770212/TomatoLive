import re
import uuid
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field, StringConstraints

from app.api.types import GeoLatitude, Longitude, UtcDatetime, text

Portal = Literal["customer", "restaurant", "rider", "staff"]
PartnerPortal = Literal["restaurant", "rider"]
PasswordPortal = Literal["restaurant", "rider", "staff"]
ROLE_OF: dict[str, str] = {
    "customer": "CUSTOMER",
    "restaurant": "RESTAURANT",
    "rider": "RIDER",
    "staff": "ADMIN",
}

# Deliberately loose: only a delivered message proves an address is real. Characters that could
# turn one address into a list of them are refused.
Email = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        to_lower=True,
        max_length=254,
        pattern=r"^[^@\s\x00-\x1f\x7f,;:<>()\[\]\"\\]+@[^@\s\x00-\x1f\x7f,;:<>()\[\]\"\\]+\.[^@\s\x00-\x1f\x7f,;:<>()\[\]\"\\]+$",
    ),
    Field(examples=["customer@example.test"]),
]


def _phone(value: str) -> str:
    digits = re.sub(r"[\s\-()]", "", value)
    if re.fullmatch(r"[6-9][0-9]{9}", digits):
        return f"+91{digits}"
    if re.fullmatch(r"\+91[6-9][0-9]{9}", digits):
        return digits
    raise ValueError("enter a 10-digit Indian mobile number")


Phone = Annotated[str, AfterValidator(_phone), Field(max_length=32, examples=["98765 43210"])]
Name = text(120)
NewPassword = Annotated[str, Field(min_length=10, max_length=128)]
Code = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[0-9]{6}$")]


class SignInOptions(BaseModel):
    google: bool


class EmailRequest(BaseModel):
    email: Email


class CodeSent(BaseModel):
    """The same reply whether or not the account exists."""

    request_id: uuid.UUID = Field(description="Send this back with the code")


class CodeRequest(BaseModel):
    request_id: uuid.UUID
    code: Code


class ResetRequest(CodeRequest):
    password: NewPassword


class PartnerRegistration(BaseModel):
    email: Email
    password: NewPassword
    name: Name  # type: ignore[valid-type]
    phone: Phone


class LoginRequest(BaseModel):
    email: Email
    password: Annotated[str, Field(min_length=1, max_length=128)]


class TwoStepNeeded(BaseModel):
    """The password was right; now send a code from the authenticator app."""

    two_step_token: str
    setup_key: str | None = Field(None, description="Only the first time: add it to the app")
    setup_link: str | None = None


class TwoStepRequest(BaseModel):
    two_step_token: str
    code: Code


class PortalRequest(BaseModel):
    portal: Portal


class PasswordChange(BaseModel):
    current_password: Annotated[str, Field(min_length=1, max_length=128)]
    new_password: NewPassword


class ProfileChange(BaseModel):
    """Fields left out keep their value."""

    name: Name | None = None  # type: ignore[valid-type]
    phone: Phone | None = None


class RestaurantProfile(BaseModel):
    name: text(200)  # type: ignore[valid-type]
    address: text(500)  # type: ignore[valid-type]
    lat: GeoLatitude
    lng: Longitude


ApprovalStatus = Literal["PENDING", "APPROVED", "REJECTED", "SUSPENDED"]


class ProfileResponse(BaseModel):
    id: uuid.UUID
    role: str
    staff_role: str | None
    name: str | None
    email: str | None
    phone: str | None
    restaurant_id: uuid.UUID | None
    restaurant: RestaurantProfile | None
    rider_id: uuid.UUID | None
    approval_status: ApprovalStatus | None = Field(
        description="Restaurants and riders only; null until they apply"
    )
    review_note: str | None
    has_password: bool
    has_google: bool = Field(description="Has signed in with Google")


class SessionResponse(BaseModel):
    id: uuid.UUID
    device: str | None
    signed_in_at: UtcDatetime
    last_used_at: UtcDatetime
    current: bool


class SessionsResponse(BaseModel):
    sessions: list[SessionResponse]


class AuthUser(BaseModel):
    id: uuid.UUID
    role: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int = Field(description="Seconds")
    user: AuthUser
