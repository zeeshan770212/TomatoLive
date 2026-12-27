import uuid
from dataclasses import asdict
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.api.types import errors
from app.errors import ForbiddenError
from app.modules.auth.dependencies import CurrentUser, Principal, StreamUser, require
from app.modules.locations.store import last_position
from app.modules.tracking import arrivals, roads
from app.modules.tracking.eta import Point
from app.modules.tracking.service import load_order
from app.modules.tracking.stream import Tracker, TrackingResponse

router = APIRouter(prefix="/api", tags=["tracking"])

EXAMPLE = """event: location
data: {"rider_id":"...","lat":17.386,"lng":78.4872,"observed_at":"2026-12-21T14:48:05Z","is_stale":false}

event: eta
data: {"order_id":"...","seconds":452,"minutes":8,"target":"DELIVERY","phase":"TO_CUSTOMER","is_approximate":true,"calculated_at":"2026-12-21T14:48:05Z"}

"""  # noqa: E501


@router.get(
    "/orders/{order_id}/track",
    summary="Follow an order live",
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "A stream of Server-Sent Events",
            "content": {"text/event-stream": {"example": EXAMPLE}},
        },
        **errors(401, 403, 404, 503),
    },
)
async def track_order(order_id: uuid.UUID, request: Request, user: StreamUser) -> TrackingResponse:
    """Server-Sent Events: a `snapshot` first, then changes as they happen.

    Events are `snapshot`, `status`, `assignment`, `location`, `eta`, `location_stale`, and
    `heartbeat`. Each `data` line is JSON. The ETA is an estimate and is recalculated with every
    rider ping. The stream closes after `DELIVERED` or `CANCELLED`. After any other disconnect,
    reconnect: the new snapshot has the current state.

    Browsers' `EventSource` cannot send the `Authorization` header, so use `fetch` and read the
    response body as a stream. Tokens from `/api/eval/actors` also work as `?token=`.
    """
    principal, claims = user
    tracker = Tracker(request.app.state.tracking, principal, order_id, claims.expires_at)
    await tracker.open()
    return TrackingResponse(tracker)


class RouteTurn(BaseModel):
    at: int = Field(description="Index in `points` where to turn")
    turn: roads.Turn
    road: str | None = Field(description="The road to turn onto, if it has a name")
    exit: int | None = Field(description="Which exit to take from a roundabout")


class RouteLeg(BaseModel):
    to: Literal["RESTAURANT", "CUSTOMER"]
    points: list[tuple[float, float]] = Field(description="`[lat, lng]` pairs, start to end")
    distance_m: int
    by_road: bool = Field(description="False for a straight line, when no road route is known")
    turns: list[RouteTurn] = Field(description="What to do on the way, in order")


class RouteResponse(BaseModel):
    legs: list[RouteLeg] = Field(description="What is left of the journey; empty once finished")


@router.get(
    "/orders/{order_id}/route",
    summary="The way an order still has to go",
    responses=errors(401, 403, 404),
)
def get_route(order_id: uuid.UUID, principal: CurrentUser) -> RouteResponse:
    """For drawing on a map, starting where the rider is now. Not for restaurants, because it
    ends at the customer's door."""
    if principal.role == "RESTAURANT":
        raise ForbiddenError("Restaurants cannot see where an order goes")
    order = load_order(principal, order_id)
    if order.status in ("DELIVERED", "CANCELLED"):
        return RouteResponse(legs=[])
    position = last_position(order.rider_id) if order.rider_id else None
    stops: list[tuple[Literal["RESTAURANT", "CUSTOMER"], Point]] = [("CUSTOMER", order.customer)]
    if order.status != "PICKED_UP":
        stops.insert(0, ("RESTAURANT", order.restaurant))
    at = Point(position.lat, position.lng) if position else order.restaurant
    legs = []
    for to, stop in stops:
        if stop != at:
            leg = roads.leg(at, stop)
            legs.append(RouteLeg.model_validate({"to": to, **asdict(leg)}))
        at = stop
    return RouteResponse(legs=legs)


class RiderArrival(BaseModel):
    order_id: uuid.UUID
    arrives_in_seconds: int | None = Field(
        description="Approximate. Null while the rider's position is not known"
    )
    is_here: bool
    collects_elsewhere_first: bool


class ArrivalsResponse(BaseModel):
    arrivals: list[RiderArrival]


@router.get(
    "/restaurants/{restaurant_id}/arrivals",
    summary="When riders reach the restaurant",
    responses=errors(401, 403),
)
def get_arrivals(
    restaurant_id: uuid.UUID, owner: Annotated[Principal, Depends(require("RESTAURANT"))]
) -> ArrivalsResponse:
    """One entry for each `READY` order that has a rider. The restaurant itself only."""
    if owner.restaurant_id != restaurant_id:
        raise ForbiddenError("You may only see your own restaurant's riders")
    return ArrivalsResponse(
        arrivals=[
            RiderArrival(
                order_id=a.order_id,
                arrives_in_seconds=a.seconds,
                is_here=a.is_here,
                collects_elsewhere_first=a.collects_elsewhere_first,
            )
            for a in arrivals.arrivals(restaurant_id)
        ]
    )
