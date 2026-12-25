import logging
import uuid
from typing import Annotated

from fastapi import APIRouter
from prometheus_client import Counter, Histogram
from pydantic import AwareDatetime, BaseModel, Field
from redis.exceptions import RedisError

from app.api.types import GeoLatitude, Longitude, UtcDatetime, errors
from app.errors import DependencyUnavailableError, ForbiddenError
from app.modules.auth.dependencies import CurrentClaims
from app.modules.locations.access import rider_id_for
from app.modules.locations.store import Position, record_ping

router = APIRouter(prefix="/api/riders", tags=["riders"])
logger = logging.getLogger(__name__)

ACCEPTED = Counter("rider_location_updates_total", "Location pings stored")
REJECTED = Counter("rider_location_rejections_total", "Location pings not stored", ["reason"])
DURATION = Histogram(
    "rider_location_write_duration_seconds",
    "Time to authorize and store one ping",
    buckets=(0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 1, 2.5),
)


class RiderLocationRequest(BaseModel):
    lat: GeoLatitude
    lng: Longitude
    accuracy_m: Annotated[float, Field(gt=0, allow_inf_nan=False, strict=True)] | None = None
    heading_deg: Annotated[float, Field(ge=0, lt=360, allow_inf_nan=False, strict=True)] | None = (
        None
    )
    speed_mps: Annotated[float, Field(ge=0, le=100, allow_inf_nan=False, strict=True)] | None = None
    sequence: Annotated[int, Field(ge=0, le=2**53 - 1, strict=True)] | None = Field(
        None, description="Increases with every ping, so late arrivals can be ignored"
    )
    client_recorded_at: AwareDatetime | None = Field(
        None, description="Diagnostic only; the server clock decides who is online"
    )


class RiderLocationResponse(BaseModel):
    rider_id: uuid.UUID
    accepted: bool = Field(description="False if a newer `sequence` was already stored")
    received_at: UtcDatetime = Field(description="When the stored position was received")


@router.post(
    "/{rider_id}/location",
    summary="Report a rider's position",
    responses=errors(401, 403, 503),
)
def report_location(
    rider_id: uuid.UUID, body: RiderLocationRequest, claims: CurrentClaims
) -> RiderLocationResponse:
    """Send every 5 seconds. A rider with no ping for 60 seconds is offline.

    Only `lat` and `lng` are required. The position is stored in Redis, never in PostgreSQL.
    """
    extra: dict[str, float | str] = {}
    if body.heading_deg is not None:
        extra["heading_deg"] = body.heading_deg
    if body.speed_mps is not None:
        extra["speed_mps"] = body.speed_mps
    try:
        with DURATION.time():
            if rider_id_for(claims) != rider_id:
                REJECTED.labels("forbidden").inc()
                raise ForbiddenError("You may only report your own location")
            receipt = record_ping(
                Position(rider_id, body.lat, body.lng, body.accuracy_m, body.sequence, extra)
            )
    except RedisError as exc:
        REJECTED.labels("unavailable").inc()
        logger.error("rider.location_failed", extra={"error_type": type(exc).__name__})
        raise DependencyUnavailableError(
            "The location could not be stored; retry with the next ping",
            code="LOCATION_UNAVAILABLE",
        ) from exc
    if receipt.accepted:
        ACCEPTED.inc()
    else:
        REJECTED.labels("stale_sequence").inc()
    return RiderLocationResponse(
        rider_id=rider_id, accepted=receipt.accepted, received_at=receipt.received_at
    )
