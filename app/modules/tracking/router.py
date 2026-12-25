import uuid

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from app.api.types import errors
from app.modules.auth.dependencies import CurrentClaims, CurrentUser
from app.modules.tracking.stream import Tracker, TrackingResponse

router = APIRouter(prefix="/api/orders", tags=["tracking"])

EXAMPLE = """event: location
data: {"rider_id":"...","lat":17.386,"lng":78.4872,"observed_at":"2026-12-21T14:48:05Z","is_stale":false}

event: eta
data: {"order_id":"...","seconds":452,"minutes":8,"target":"DELIVERY","phase":"TO_CUSTOMER","is_approximate":true,"calculated_at":"2026-12-21T14:48:05Z"}

"""  # noqa: E501


@router.get(
    "/{order_id}/track",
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
async def track_order(
    order_id: uuid.UUID, request: Request, principal: CurrentUser, claims: CurrentClaims
) -> TrackingResponse:
    """Server-Sent Events: a `snapshot` first, then changes as they happen.

    Events are `snapshot`, `status`, `assignment`, `location`, `eta`, `location_stale`, and
    `heartbeat`. Each `data` line is JSON. The ETA is an estimate and is recalculated with every
    rider ping. The stream closes after `DELIVERED` or `CANCELLED`. After any other disconnect,
    reconnect: the new snapshot has the current state.

    Browsers' `EventSource` cannot send the `Authorization` header, so use `fetch` and read the
    response body as a stream.
    """
    tracker = Tracker(request.app.state.tracking, principal, order_id, claims.expires_at)
    await tracker.open()
    return TrackingResponse(tracker)
