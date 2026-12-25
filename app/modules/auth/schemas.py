import uuid
from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints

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
