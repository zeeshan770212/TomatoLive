"""One customer's live view of one order, as Server-Sent Events (Document 05, Section 12)."""

import json
import logging
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

from prometheus_client import Counter, Gauge
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from app.config import get_settings
from app.errors import AppError, DependencyUnavailableError
from app.infrastructure.redis import order_channel, rider_channel
from app.modules.auth.dependencies import Principal
from app.modules.locations.store import LastPosition, last_position
from app.modules.tracking.eta import Point, estimate
from app.modules.tracking.hub import Hub, Inbox
from app.modules.tracking.service import TrackedOrder, load_order

logger = logging.getLogger(__name__)

ACTIVE = Gauge(
    "tracking_sse_connections_active", "Open tracking streams", multiprocess_mode="livesum"
)
CLOSED = Counter("tracking_sse_disconnects_total", "Closed tracking streams", ["reason"])

# Events can arrive late or twice, so a status is only sent if it moves the order forward.
PROGRESS = {
    "PLACED": 0,
    "ACCEPTED": 1,
    "READY": 2,
    "PICKED_UP": 3,
    "DELIVERED": 4,
    "CANCELLED": 4,
}
FINISHED = {"DELIVERED": "COMPLETED", "CANCELLED": "CANCELLED"}


class Tracker:
    def __init__(
        self, hub: Hub, principal: Principal, order_id: uuid.UUID, expires_at: float
    ) -> None:
        self._hub = hub
        self._principal = principal
        self._order_id = order_id
        self._expires_at = expires_at  # of the access token, in Unix seconds
        self._inbox = Inbox(get_settings().sse_client_buffer_max_events)
        self._order: TrackedOrder
        self._position: LastPosition | None = None
        self._first: str
        self._eta_sent = 0.0
        self._reason = "client_left"
        self._open = False

    async def open(self) -> None:
        """Authorize, subscribe, and take the first snapshot, so failures are normal errors."""
        await run_in_threadpool(load_order, self._principal, self._order_id)
        if self._hub.streams >= get_settings().sse_max_connections_per_process:
            raise DependencyUnavailableError(
                "Too many live connections; retry shortly", code="TRACKING_UNAVAILABLE"
            )
        self._open = True
        self._hub.streams += 1
        ACTIVE.inc()
        try:
            await self._hub.join(order_channel(self._order_id), self._inbox)
            self._first = await self._snapshot()
        except BaseException:
            self._reason = "failed_to_open"
            self.close()
            raise

    def close(self) -> None:
        if self._open:
            self._open = False
            self._hub.leave(self._inbox)
            self._hub.streams -= 1
            ACTIVE.dec()
            CLOSED.labels(self._reason).inc()

    async def events(self) -> AsyncIterator[str]:
        """Runs until the order finishes, the token expires, or the client leaves."""
        try:
            yield "retry: 2000\n" + self._first
            interval = get_settings().sse_heartbeat_interval_seconds
            heartbeat_at = time.monotonic() + interval
            while self._order.status not in FINISHED:
                remaining = self._expires_at - time.time()
                if remaining <= 0:
                    self._reason = "token_expired"
                    return
                event = await self._inbox.next(min(heartbeat_at - time.monotonic(), remaining))
                if event is not None:
                    name, data = event
                    if name == "overflow":
                        self._reason = "too_slow"
                        return
                    for text in await self._handle(name, data):
                        yield text
                if time.monotonic() >= heartbeat_at:
                    heartbeat_at = time.monotonic() + interval
                    yield _sse("heartbeat", {"at": _iso()})
            self._reason = "order_finished"
        except (AppError, SQLAlchemyError, RedisError) as error:
            # Too late for an error response. The client reconnects and gets a snapshot.
            self._reason = "dependency_failed"
            logger.warning(
                "tracking.stream_failed",
                extra={"order_id": self._order_id, "error_type": type(error).__name__},
            )

    async def _handle(self, name: str, data: dict[str, Any]) -> list[str]:
        order = self._order
        if name == "resync":
            return [await self._snapshot()]

        if name == "status":
            if PROGRESS[data["status"]] <= PROGRESS[order.status]:
                return []
            order.status = data["status"]
            sent = [_sse("status", data)]
            if order.status == "PICKED_UP":
                sent += self._eta(changed=True)
            return sent

        if name == "assignment":
            if data["rider_id"] == order.rider_id:
                return []
            order.rider_id = data["rider_id"]
            await self._follow_rider()
            assignment = {
                "order_id": data["order_id"],
                "rider_id": data["rider_id"],
                "status": "ASSIGNED",
                "assigned_at": data["occurred_at"],
            }
            return [_sse("assignment", assignment), *self._location(), *self._eta(changed=True)]

        if name == "location":
            position = LastPosition(
                lat=data["lat"],
                lng=data["lng"],
                received_at_ms=data["observed_at_ms"],
                is_stale=False,
                low_accuracy=data["low_accuracy"],
            )
            if self._position and position.received_at_ms < self._position.received_at_ms:
                return []
            self._position = position
            return [*self._location(), *self._eta()]

        if name == "location_stale":
            last_ms = data["last_observed_at_ms"]
            if self._position and self._position.received_at_ms > last_ms:
                return []  # the rider has already come back
            if self._position:
                self._position = self._position.as_stale()
            stale = {
                "rider_id": data["rider_id"],
                "last_observed_at": _iso(last_ms),
                "tracking_state": "LOCATION_STALE",
                "eta": None,
            }
            return [_sse("location_stale", stale)]
        return []

    async def _snapshot(self) -> str:
        """Everything the client needs to draw the order, whatever it saw before."""
        self._order = order = await run_in_threadpool(load_order, self._principal, self._order_id)
        self._position = None
        if order.rider_id and order.status not in FINISHED:
            await self._follow_rider()
        assignment = None
        if order.rider_id and order.assigned_at:
            assignment = {
                "rider_id": order.rider_id,
                "status": order.assignment_status,
                "assigned_at": _iso(order.assigned_at),
            }
        return _sse(
            "snapshot",
            {
                "order_id": str(order.order_id),
                "status": order.status,
                "assignment": assignment,
                "rider_location": self._location_data(),
                "eta": self._eta_data(),
                "tracking_state": self._state(),
            },
        )

    async def _follow_rider(self) -> None:
        # Subscribe first: a ping sent in between then arrives as an event.
        await self._hub.join(rider_channel(self._order.rider_id), self._inbox)
        self._position = await run_in_threadpool(last_position, self._order.rider_id)

    def _state(self) -> str:
        if self._order.status in FINISHED:
            return FINISHED[self._order.status]
        if self._order.rider_id is None:
            return "WAITING_FOR_RIDER"
        if self._position is None:
            return "LOCATION_UNAVAILABLE"
        return "LOCATION_STALE" if self._position.is_stale else "LIVE"

    def _location_data(self) -> dict[str, Any] | None:
        position = self._position
        if position is None:
            return None
        return {
            "rider_id": self._order.rider_id,
            "lat": position.lat,
            "lng": position.lng,
            "observed_at": _iso(position.received_at_ms),
            "is_stale": position.is_stale,
        }

    def _location(self) -> list[str]:
        data = self._location_data()
        return [_sse("location", data)] if data else []

    def _eta_data(self) -> dict[str, Any] | None:
        """None rather than a guess when the rider's position is missing, old, or vague."""
        position, order = self._position, self._order
        if position is None or position.is_stale or position.low_accuracy:
            return None
        eta = estimate(
            Point(position.lat, position.lng),
            order.restaurant,
            order.customer,
            picked_up=order.status == "PICKED_UP",
        )
        return {
            "order_id": str(order.order_id),
            "seconds": eta.seconds,
            "minutes": eta.minutes,
            "target": "DELIVERY",
            "phase": eta.phase,
            "is_approximate": True,
            "calculated_at": _iso(),
        }

    def _eta(self, *, changed: bool = False) -> list[str]:
        """An ETA event. Only plain location updates can be throttled, not real changes."""
        wait = get_settings().eta_min_recalc_interval_seconds
        if not changed and time.monotonic() - self._eta_sent < wait:
            return []
        data = self._eta_data()
        if data is None:
            return []
        self._eta_sent = time.monotonic()
        return [_sse("eta", data)]


class TrackingResponse(StreamingResponse):
    def __init__(self, tracker: Tracker) -> None:
        super().__init__(
            tracker.events(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache, no-transform",
                "X-Accel-Buffering": "no",  # stops nginx holding events back
            },
        )
        self._tracker = tracker

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            # Here and not in the generator, which a disconnect can leave suspended.
            self._tracker.close()


def _sse(name: str, data: dict[str, Any]) -> str:
    return f"event: {name}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


def _iso(moment: datetime | int | None = None) -> str:
    if moment is None:
        moment = datetime.now(UTC)
    elif isinstance(moment, int):
        moment = datetime.fromtimestamp(moment / 1000, UTC)
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")
