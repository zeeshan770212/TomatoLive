"""Field types and documentation helpers shared by the API schemas."""

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import Query
from pydantic import AfterValidator, BaseModel, Field, StringConstraints


def _no_nul(value: str) -> str:
    # PostgreSQL text cannot store NUL; without this the insert fails with a 500.
    if "\x00" in value:
        raise ValueError("must not contain null characters")
    return value


def text(max_length: int, min_length: int = 1) -> Any:
    return Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=min_length, max_length=max_length),
        AfterValidator(_no_nul),
    ]


# Strict: "17.3" and true are errors, not numbers.
Latitude = Annotated[float, Field(ge=-90, le=90, allow_inf_nan=False, strict=True)]
# Redis GEO cannot index points nearer the poles than this.
GeoLatitude = Annotated[
    float, Field(ge=-85.05112878, le=85.05112878, allow_inf_nan=False, strict=True)
]
Longitude = Annotated[float, Field(ge=-180, le=180, allow_inf_nan=False, strict=True)]
UtcDatetime = Annotated[datetime, AfterValidator(lambda value: value.astimezone(UTC))]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=100_000)]
Money = Annotated[float, Field(description="Major currency units, e.g. 500.00 is ₹500.00")]


def page[T](rows: Sequence[T], limit: int) -> tuple[Sequence[T], bool]:
    """Splits rows fetched with `limit + 1` into the page and whether there are more."""
    return rows[:limit], len(rows) > limit


def to_major(minor: int) -> float:
    """For JSON output only. Arithmetic and storage always use integer minor units."""
    return minor / 100


class ErrorDetail(BaseModel):
    code: str = Field(examples=["INVALID_STATE_TRANSITION"])
    message: str
    details: dict[str, Any] | None = None
    request_id: str | None = None


class ErrorResponse(BaseModel):
    error: ErrorDetail


_MEANINGS = {
    400: "Malformed request or missing header",
    401: "Missing or invalid credentials",
    403: "The caller may not do this",
    404: "Not found",
    409: "Conflicts with the current state",
    413: "Body is too large",
    422: "Invalid request data",
    429: "Too many requests; see `Retry-After`",
    503: "A required service is unavailable; retry",
}


def errors(*statuses: int) -> dict[int | str, dict[str, Any]]:
    return {s: {"model": ErrorResponse, "description": _MEANINGS[s]} for s in statuses}
