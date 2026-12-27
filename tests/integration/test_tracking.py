"""Streams are read over HTTP from two real servers: test clients buffer whole responses."""

import json
import queue
import socket
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import httpx
import pytest
import uvicorn

from app.config import get_settings
from app.infrastructure.redis import (
    RIDERS_LAST_SEEN,
    get_redis,
    order_channel,
    rider_channel,
    rider_location_key,
)
from app.main import create_app
from app.modules.auth.security import create_token
from app.modules.dispatch.engine import dispatch
from app.modules.locations.store import remove_offline
from app.modules.tracking import stream as stream_module
from app.workers.publisher import publish_pending
from tests.helpers import bearer, code
from tests.integration.conftest import Shop

CUSTOMER = {"lat": 17.4, "lng": 78.5}
END = ("end", {})


@pytest.fixture(scope="module")
def servers() -> Iterator[list[str]]:
    running = []
    for _ in range(2):
        server = uvicorn.Server(
            uvicorn.Config(create_app(), port=0, log_config=None, timeout_graceful_shutdown=1)
        )
        thread = threading.Thread(target=server.run)
        thread.start()
        running.append((server, thread))
    deadline = time.monotonic() + 10
    while not all(server.started for server, _ in running):
        assert time.monotonic() < deadline
        time.sleep(0.02)
    yield [f"http://127.0.0.1:{s.servers[0].sockets[0].getsockname()[1]}" for s, _ in running]
    for server, thread in running:
        server.should_exit = True
        thread.join(10)
        assert not thread.is_alive()


class Stream:
    def __init__(self, response: httpx.Response) -> None:
        self.headers = response.headers
        self._events: queue.Queue[tuple[str, dict[str, Any]]] = queue.Queue()
        self._thread = threading.Thread(target=self._read, args=(response,), daemon=True)
        self._thread.start()

    def _read(self, response: httpx.Response) -> None:
        name = ""
        try:
            for line in response.iter_lines():
                if line.startswith("event: "):
                    name = line.removeprefix("event: ")
                elif line.startswith("data: "):
                    self._events.put((name, json.loads(line.removeprefix("data: "))))
        except (httpx.HTTPError, httpx.StreamError):
            pass
        self._events.put(END)

    def next(self, name: str, timeout: float = 5) -> dict[str, Any]:
        """The very next event, which must have this name."""
        actual, data = self._events.get(timeout=timeout)
        assert actual == name, (actual, data)
        return data

    def quiet(self, seconds: float = 0.3) -> bool:
        time.sleep(seconds)
        return self._events.empty()


Track = Callable[..., Any]


@pytest.fixture
def track(servers: list[str], shop: Shop) -> Track:
    @contextmanager
    def connect(order_id: str, actor: dict[str, Any] | None = None, server: int = 0) -> Any:
        with (
            httpx.Client(base_url=servers[server], timeout=10) as client,
            client.stream(
                "GET", f"/api/orders/{order_id}/track", headers=bearer(actor or shop.customer)
            ) as response,
        ):
            assert response.status_code == 200, response.read()
            try:
                yield Stream(response)
            finally:
                # Hang up as a real client does. On Linux, only closing a socket that another
                # thread is still reading would leave the connection open.
                with suppress(OSError):
                    sock = response.extensions["network_stream"].get_extra_info("socket")
                    sock.shutdown(socket.SHUT_RDWR)

    return connect


@dataclass
class Trip:
    shop: Shop
    order_id: str
    rider: dict[str, Any]

    def ping(self, lat: float = 17.385, lng: float = 78.4867, **extra: Any) -> None:
        response = self.shop.api.client.post(
            f"/api/riders/{self.rider['id']}/location",
            json={"lat": lat, "lng": lng, **extra},
            headers=bearer(self.rider),
        )
        assert response.json()["accepted"] is True

    def status(self, status: str) -> None:
        actor = self.shop.restaurant if status == "CANCELLED" else self.rider
        assert self.shop.api.status(actor, self.order_id, status).status_code == 200
        publish_pending()


def assign(shop: Shop, order_id: str) -> Trip:
    """Through dispatch, so the same events are written as in production."""
    dispatch(uuid.UUID(order_id))
    for rider in (shop.rider, shop.other_rider):
        path = f"/api/riders/{rider['id']}/offers"
        for offer in shop.api.get(path, rider).json()["offers"]:
            if offer["order_id"] == order_id:
                url = f"{path}/{offer['offer_id']}/accept"
                response = shop.api.client.post(url, headers=bearer(rider))
                assert response.status_code == 200
                return Trip(shop, order_id, rider)
    raise AssertionError("no offer")


@pytest.fixture
def trip(shop: Shop) -> Trip:
    """An assigned order whose events have all been published already."""
    trip = assign(shop, shop.order_at("READY")["id"])
    publish_pending()
    return trip


def subscribers(channel: str) -> int:
    count: int = get_redis().pubsub_numsub(channel)[0][1]
    return count


def eventually(check: Callable[[], bool], seconds: float = 5) -> None:
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline, "did not happen in time"
        time.sleep(0.02)


def test_customer_follows_the_whole_delivery(shop: Shop, track: Track) -> None:
    order_id = shop.order_at("PLACED")["id"]
    publish_pending()
    with track(order_id) as stream:
        assert stream.headers["content-type"].startswith("text/event-stream")
        assert stream.headers["cache-control"] == "no-cache, no-transform"
        assert stream.headers["x-accel-buffering"] == "no"
        first = stream.next("snapshot")
        assert first == {
            "order_id": order_id,
            "status": "PLACED",
            "assignment": None,
            "rider_location": None,
            "eta": None,
            "tracking_state": "WAITING_FOR_RIDER",
        }
        for status in ("ACCEPTED", "READY"):
            shop.api.status(shop.restaurant, order_id, status)
            publish_pending()
            assert stream.next("status")["status"] == status

        trip = assign(shop, order_id)
        publish_pending()
        assignment = stream.next("assignment")
        assert (assignment["rider_id"], assignment["status"]) == (trip.rider["id"], "ASSIGNED")
        # The last known position comes at once, without waiting for the next ping.
        assert stream.next("location")["rider_id"] == trip.rider["id"]
        assert stream.next("eta")["phase"] == "TO_PICKUP"

        trip.ping()
        location = stream.next("location")
        assert (location["lat"], location["lng"]) == (17.385, 78.4867)
        assert location["is_stale"] is False
        at_restaurant = stream.next("eta")

        trip.status("PICKED_UP")
        assert stream.next("status")["status"] == "PICKED_UP"
        eta = stream.next("eta")
        assert (eta["phase"], eta["target"], eta["is_approximate"]) == (
            "TO_CUSTOMER",
            "DELIVERY",
            True,
        )
        assert 0 < eta["seconds"] < at_restaurant["seconds"]

        order = shop.api.get(f"/api/orders/{order_id}", shop.customer).json()
        end = order["delivery_address"]
        previous = eta["seconds"]
        for step in (0.25, 0.5, 0.75, 1):
            trip.ping(
                17.385 + (end["lat"] - 17.385) * step, 78.4867 + (end["lng"] - 78.4867) * step
            )
            stream.next("location")
            now = stream.next("eta")["seconds"]
            assert now < previous
            previous = now
        assert previous == 0

        trip.status("DELIVERED")
        assert stream.next("status")["status"] == "DELIVERED"
        assert stream.next("end") == {}  # the server closes the stream


def test_only_people_involved_in_the_order_may_watch(
    shop: Shop, trip: Trip, track: Track, servers: list[str]
) -> None:
    stranger = shop.rider if trip.rider is shop.other_rider else shop.other_rider
    path = f"{servers[0]}/api/orders/{trip.order_id}/track"
    for actor in (shop.other_customer, shop.other_restaurant, stranger):
        refused = httpx.get(path, headers=bearer(actor))
        assert (refused.status_code, code(refused)) == (403, "FORBIDDEN")
    assert httpx.get(path).status_code == 401
    missing = httpx.get(
        f"{servers[0]}/api/orders/{uuid.uuid4()}/track", headers=bearer(shop.customer)
    )
    assert (missing.status_code, code(missing)) == (404, "ORDER_NOT_FOUND")
    for actor in (shop.customer, shop.restaurant, trip.rider, shop.admin):
        with track(trip.order_id, actor) as stream:
            assert stream.next("snapshot")["tracking_state"] == "LIVE"


def test_only_evaluation_tokens_may_be_in_the_address(
    shop: Shop, trip: Trip, servers: list[str]
) -> None:
    path = f"{servers[0]}/api/orders/{trip.order_id}/track"
    evaluation = create_token(uuid.UUID(shop.customer["id"]), "CUSTOMER", timedelta(minutes=5))
    with httpx.stream("GET", path, params={"token": evaluation}) as stream:
        assert stream.status_code == 200
    session = create_token(
        uuid.UUID(shop.customer["id"]), "CUSTOMER", timedelta(minutes=5), uuid.uuid4()
    )
    for token in (session, "nonsense", ""):
        refused = httpx.get(path, params={"token": token})
        assert (refused.status_code, code(refused)) == (401, "UNAUTHORIZED")
    other = f"{servers[0]}/api/orders/{trip.order_id}"
    assert httpx.get(other, params={"token": evaluation}).status_code == 401


def test_reconnecting_shows_the_current_state(trip: Trip, track: Track) -> None:
    with track(trip.order_id) as stream:
        assert stream.next("snapshot")["status"] == "READY"
    trip.status("PICKED_UP")
    trip.ping(17.39, 78.49)
    with track(trip.order_id) as stream:
        snapshot = stream.next("snapshot")
    assert (snapshot["status"], snapshot["tracking_state"]) == ("PICKED_UP", "LIVE")
    assert snapshot["assignment"]["status"] == "PICKED_UP"
    assert (snapshot["rider_location"]["lat"], snapshot["eta"]["phase"]) == (17.39, "TO_CUSTOMER")


@pytest.mark.parametrize(
    ("steps", "state"),
    [(["PICKED_UP", "DELIVERED"], "COMPLETED"), (["CANCELLED"], "CANCELLED")],
)
def test_finished_orders_send_one_snapshot_without_the_rider(
    trip: Trip, track: Track, steps: list[str], state: str
) -> None:
    for step in steps:
        trip.status(step)
    with track(trip.order_id) as stream:
        snapshot = stream.next("snapshot")
        stream.next("end")
    assert snapshot["tracking_state"] == state
    # Where a rider goes after the delivery is not the customer's business.
    assert snapshot["rider_location"] is None and snapshot["eta"] is None


def test_cancelling_ends_the_stream(trip: Trip, track: Track) -> None:
    with track(trip.order_id) as stream:
        stream.next("snapshot")
        trip.status("CANCELLED")
        assert stream.next("status")["status"] == "CANCELLED"
        stream.next("end")


def test_late_and_repeated_events_never_move_the_order_back(shop: Shop, track: Track) -> None:
    # Nothing is published yet, so four old events arrive after the snapshot.
    trip = assign(shop, shop.order_at("READY")["id"])
    with track(trip.order_id) as stream:
        assert stream.next("snapshot")["status"] == "READY"
        assert publish_pending() == 5
        assert stream.quiet()
        trip.status("PICKED_UP")
        stream.next("status")
        stream.next("eta")
        again = {"order_id": trip.order_id, "status": "PICKED_UP", "occurred_at": "x"}
        get_redis().publish(
            order_channel(trip.order_id), json.dumps({"event": "status", "data": again})
        )
        assert stream.quiet()


def test_changes_during_connection_are_not_missed(shop: Shop, track: Track) -> None:
    for delay in range(12):
        order_id = shop.order_at("ACCEPTED")["id"]
        publish_pending()

        def make_ready(order_id: str = order_id, delay: int = delay) -> None:
            time.sleep(delay / 1000)
            shop.api.status(shop.restaurant, order_id, "READY")
            publish_pending()

        change = threading.Thread(target=make_ready)
        change.start()
        with track(order_id) as stream:
            status = stream.next("snapshot")["status"]
            if status != "READY":
                status = stream.next("status")["status"]
        change.join()
        assert status == "READY"


def test_a_silent_rider_is_reported_and_can_return(trip: Trip, track: Track) -> None:
    rider_id = trip.rider["id"]
    with track(trip.order_id) as stream:
        stream.next("snapshot")
        long_ago = 1_700_000_000_000
        get_redis().zadd(RIDERS_LAST_SEEN, {rider_id: long_ago})
        get_redis().hset(rider_location_key(rider_id), "received_at_ms", long_ago)
        # The stream knows a newer position than this sweep reports, so it must not flicker.
        remove_offline()
        assert stream.quiet()
    with track(trip.order_id) as stream:
        snapshot = stream.next("snapshot")
        assert snapshot["tracking_state"] == "LOCATION_STALE"
        assert snapshot["rider_location"]["is_stale"] is True
        assert snapshot["eta"] is None
        trip.ping()
        assert stream.next("location")["is_stale"] is False
        stream.next("eta")

        now, _ = get_redis().time()
        time.sleep(1.1)  # so the sweep reports a time after the ping above
        last = {"rider_id": rider_id, "last_observed_at_ms": (now + 1) * 1000}
        get_redis().publish(
            rider_channel(rider_id), json.dumps({"event": "location_stale", "data": last})
        )
        stale = stream.next("location_stale")
        assert (stale["tracking_state"], stale["eta"]) == ("LOCATION_STALE", None)
        trip.ping()
        stream.next("location")
        stream.next("eta")

    get_redis().delete(rider_location_key(rider_id))
    with track(trip.order_id) as stream:
        assert stream.next("snapshot")["tracking_state"] == "LOCATION_UNAVAILABLE"


def test_vague_positions_do_not_change_the_eta(trip: Trip, track: Track) -> None:
    with track(trip.order_id) as stream:
        stream.next("snapshot")
        trip.ping(accuracy_m=900)
        stream.next("location")
        assert stream.quiet()


def test_every_server_delivers_the_same_events(trip: Trip, track: Track) -> None:
    with track(trip.order_id, server=0) as one, track(trip.order_id, server=1) as two:
        for stream in (one, two):
            stream.next("snapshot")
        trip.ping(17.391, 78.491)
        assert one.next("location") == two.next("location")
        for stream in (one, two):
            stream.next("eta")
        trip.status("PICKED_UP")
        assert one.next("status") == two.next("status")


def test_disconnecting_releases_everything(trip: Trip, track: Track) -> None:
    channels = (order_channel(trip.order_id), rider_channel(trip.rider["id"]))
    with track(trip.order_id) as first:
        first.next("snapshot")
        with track(trip.order_id) as second:
            second.next("snapshot")
            assert [subscribers(c) for c in channels] == [1, 1]  # one shared connection
        trip.ping()
        first.next("location")  # one client leaving does not affect the other
    eventually(lambda: [subscribers(c) for c in channels] == [0, 0])
    eventually(lambda: stream_module.ACTIVE._value.get() == 0)
    with track(trip.order_id) as third:
        third.next("snapshot")
        trip.ping()
        third.next("location")


def test_lost_redis_connection_brings_a_fresh_snapshot(trip: Trip, track: Track) -> None:
    database = str(get_redis().connection_pool.connection_kwargs["db"])
    with track(trip.order_id) as stream:
        stream.next("snapshot")
        for client in get_redis().client_list(_type="pubsub"):
            if client["db"] == database:  # other test processes share this server
                get_redis().client_kill_filter(_id=client["id"])
        trip.status("PICKED_UP")  # published while nobody is listening
        assert stream.next("snapshot")["status"] == "PICKED_UP"
        trip.ping()
        stream.next("location")


def use_settings(monkeypatch: pytest.MonkeyPatch, **changes: Any) -> None:
    changed = get_settings().model_copy(update=changes)
    monkeypatch.setattr(stream_module, "get_settings", lambda: changed)


def test_heartbeats(trip: Trip, track: Track, monkeypatch: pytest.MonkeyPatch) -> None:
    use_settings(monkeypatch, sse_heartbeat_interval_seconds=1)
    with track(trip.order_id) as stream:
        stream.next("snapshot")
        assert stream.next("heartbeat")["at"].endswith("Z")
        stream.next("heartbeat")


def test_eta_can_be_throttled_without_delaying_locations(
    trip: Trip, track: Track, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_settings(monkeypatch, eta_min_recalc_interval_seconds=60)
    with track(trip.order_id) as stream:
        stream.next("snapshot")
        trip.ping()
        stream.next("location")
        stream.next("eta")
        trip.ping()
        stream.next("location")
        trip.status("PICKED_UP")
        stream.next("status")
        stream.next("eta")  # a new phase is always worth sending


def test_connection_limit(
    trip: Trip, track: Track, servers: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    use_settings(monkeypatch, sse_max_connections_per_process=1)
    path = f"{servers[0]}/api/orders/{trip.order_id}/track"
    with track(trip.order_id) as stream:
        stream.next("snapshot")
        refused = httpx.get(path, headers=bearer(trip.shop.customer))
        assert (refused.status_code, code(refused)) == (503, "TRACKING_UNAVAILABLE")


def test_the_stream_ends_with_the_access_token(trip: Trip, track: Track) -> None:
    customer = trip.shop.customer
    token = create_token(uuid.UUID(customer["id"]), "CUSTOMER", timedelta(seconds=2))
    with track(trip.order_id, {"token": token}) as stream:
        stream.next("snapshot")
        stream.next("end")
