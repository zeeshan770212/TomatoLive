import uuid
from typing import Annotated, Literal, Self

from pydantic import BaseModel, Field, StringConstraints, model_validator

from app.api.types import GeoLatitude, Longitude, text

# Deliberately loose: only a delivered message proves an address is real.
Email = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        to_lower=True,
        max_length=320,
        pattern=r"^[^@\s\x00-\x1f]+@[^@\s\x00-\x1f]+\.[^@\s\x00-\x1f]+$",
    ),
    Field(examples=["customer@example.test"]),
]


class RegisterRequest(BaseModel):
    email: Email
    password: Annotated[str, Field(min_length=8, max_length=128)]


class RestaurantProfile(BaseModel):
    name: text(200)  # type: ignore[valid-type]
    address: text(500)  # type: ignore[valid-type]
    lat: GeoLatitude
    lng: Longitude


class SignUpRequest(RegisterRequest):
    role: Literal["CUSTOMER", "RESTAURANT", "RIDER"] = "CUSTOMER"
    restaurant: RestaurantProfile | None = Field(None, description="Required for a restaurant")

    @model_validator(mode="after")
    def _restaurant_needs_a_profile(self) -> Self:
        if (self.role == "RESTAURANT") != (self.restaurant is not None):
            raise ValueError("restaurant is required for the RESTAURANT role, and only for it")
        return self


class ProfileResponse(BaseModel):
    id: uuid.UUID
    role: str
    email: str | None
    restaurant_id: uuid.UUID | None
    restaurant: RestaurantProfile | None
    rider_id: uuid.UUID | None


class LoginRequest(BaseModel):
    email: Email
    password: Annotated[str, Field(min_length=1, max_length=128)]


class AuthUser(BaseModel):
    id: uuid.UUID
    role: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int = Field(description="Seconds until the token expires")
    user: AuthUser
