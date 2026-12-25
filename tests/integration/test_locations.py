import json
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from sqlalchemy import event, update

from app.infrastructure.database import get_engine, transaction
from app.infrastructure.redis import (
    RIDERS_GEO,
    RIDERS_LAST_SEEN,
    auth_active_key,
    connect,
    get_redis,
    rider_channel,
    rider_location_key,
)
from app.models import Rider, User
from app.modules.locations import access, store
from app.modules.locations.store import Position, mark_online, nearby_online, remove_offline
from tests.helpers import bearer, code
from tests.integration.conftest import Shop

HERE = {"lat": 17.4, "lng": 78.5}


def ping(shop: Shop, body: dict[str, Any], rider: dict[str, Any] | None = None) -> Any:
    rider = rider or shop.rider
    return shop.api.client.post(
        f"/api/riders/{rider['id']}/location", json=body, headers=bearer(rider)
    )


def seen_seconds_ago(rider_id: object, seconds: float) -> None:
    """Move a rider's last ping into the past, by the Redis clock."""
    now, micros = get_redis().time()
    then = now * 1000 + micros // 1000 - int(seconds * 1000)
    get_redis().zadd(RIDERS_LAST_SEEN, {str(rider_id): then})
    get_redis().hset(rider_location_key(rider_id), "received_at_ms", then)


def online_ids() -> set[str]:
    return {str(r.rider_id) for r in nearby_online(HERE["lat"], HERE["lng"], 20_000, 100)}


def test_ping_updates_every_structure(shop: Shop) -> None:
    before = time.time()
    response = ping(shop, HERE)
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"rider_id", "accepted", "received_at"}
    assert (body["rider_id"], body["accepted"]) == (shop.rider["id"], True)
    assert body["received_at"].endswith("Z")

    client, rider_id = get_redis(), shop.rider["id"]
    lng, lat = client.geopos(RIDERS_GEO, rider_id)[0]
    assert (lat, lng) == pytest.approx((HERE["lat"], HERE["lng"]), abs=1e-4)
    score = client.zscore(RIDERS_LAST_SEEN, rider_id)
    assert score is not None and score / 1000 == pytest.approx(before, abs=5)
    stored = client.hgetall(rider_location_key(rider_id))
    assert stored == {"lat": "17.4", "lng": "78.5", "received_at_ms": f"{score:.0f}"}
    assert 290 < client.ttl(rider_location_key(rider_id)) <= 300


def test_optional_details_are_stored_and_replaced(shop: Shop) -> None:
    details = {"accuracy_m": 12.5, "heading_deg": 180.0, "speed_mps": 5.2, "sequence": 842}
    extra = {"client_recorded_at": "2020-01-01T00:00:00Z", "unknown": 1}
    assert ping(shop, HERE | details | extra).status_code == 200
    key = rider_location_key(shop.rider["id"])
    stored = get_redis().hgetall(key)
    assert {k: float(stored[k]) for k in details} == details
    ping(shop, HERE)
    assert set(get_redis().hgetall(key)) == {"lat", "lng", "received_at_ms"}


@pytest.mark.parametrize(
    "bad",
    [
        {"lat": 91},
        {"lat": 86},
        {"lng": -181},
        {"lat": "17.4"},
        {"lat": None},
        {"accuracy_m": 0},
        {"heading_deg": 360},
        {"speed_mps": -1},
        {"sequence": -1},
        {"sequence": 1.5},
        {"client_recorded_at": "2026-01-01T00:00:00"},
    ],
)
def test_invalid_pings_store_nothing(shop: Shop, bad: dict[str, Any]) -> None:
    before = get_redis().hgetall(rider_location_key(shop.rider["id"]))
    response = ping(shop, HERE | bad)
    assert (response.status_code, code(response)) == (422, "VALIDATION_ERROR")
    assert get_redis().hgetall(rider_location_key(shop.rider["id"])) == before


def test_non_finite_coordinates_are_rejected(shop: Shop) -> None:
    for value in ("NaN", "Infinity", "-Infinity"):
        response = shop.api.client.post(
            f"/api/riders/{shop.rider['id']}/location",
            content=f'{{"lat": {value}, "lng": 1}}',
            headers=bearer(shop.rider) | {"Content-Type": "application/json"},
        )
        assert response.status_code == 422


def test_only_the_rider_can_report(shop: Shop) -> None:
    before = get_redis().hgetall(rider_location_key(shop.rider["id"]))
    path = f"/api/riders/{shop.rider['id']}/location"
    for actor in (shop.other_rider, shop.customer, shop.restaurant, shop.admin):
        response = shop.api.client.post(path, json=HERE, headers=bearer(actor))
        assert (response.status_code, code(response)) == (403, "FORBIDDEN")
    assert shop.api.client.post(path, json=HERE).status_code == 401
    assert get_redis().hgetall(rider_location_key(shop.rider["id"])) == before


@pytest.mark.parametrize("change", [(User, "is_active"), (Rider, "is_enabled")])
def test_disabled_riders_stop_within_the_cache_lifetime(shop: Shop, change: Any) -> None:
    assert ping(shop, HERE).status_code == 200
    model, column = change
    with transaction() as session:
        session.execute(update(model).values({column: False}))
    key = next(k for k in get_redis().scan_iter(auth_active_key("*", "*")))
    assert 0 < get_redis().ttl(key) <= 30
    get_redis().delete(key)  # what expiry does
    assert ping(shop, HERE).status_code == 403


def test_repeated_pings_run_no_sql(shop: Shop) -> None:
    ping(shop, HERE)
    statements: list[str] = []

    def record(*args: Any) -> None:
        statements.append(args[2])

    event.listen(get_engine(), "before_cursor_execute", record)
    try:
        for _ in range(5):
            assert ping(shop, HERE).status_code == 200
        assert statements == []
        shop.api.get(f"/api/orders/{uuid.uuid4()}", shop.customer)
        assert statements  # the listener does see ordinary requests
    finally:
        event.remove(get_engine(), "before_cursor_execute", record)


def test_older_sequences_cannot_overwrite(shop: Shop) -> None:
    first = ping(shop, HERE | {"sequence": 10}).json()
    for sequence in (10, 9):
        late = ping(shop, {"lat": 17.0, "lng": 78.0, "sequence": sequence})
        assert (late.status_code, late.json()["accepted"]) == (200, False)
        assert late.json()["received_at"] == first["received_at"]
    assert get_redis().hget(rider_location_key(shop.rider["id"]), "lat") == "17.4"
    assert ping(shop, HERE | {"sequence": 11}).json()["accepted"] is True
    assert ping(shop, HERE).json()["accepted"] is True


def test_restarted_app_can_reset_its_sequence_after_going_offline(shop: Shop) -> None:
    ping(shop, HERE | {"sequence": 1000})
    seen_seconds_ago(shop.rider["id"], 61)
    assert ping(shop, HERE | {"sequence": 1}).json()["accepted"] is True


def test_concurrent_sequences_keep_the_newest(shop: Shop) -> None:
    ping(shop, HERE)
    with ThreadPoolExecutor(10) as pool:
        list(pool.map(lambda n: ping(shop, HERE | {"sequence": n}), range(50)))
    assert get_redis().hget(rider_location_key(shop.rider["id"]), "sequence") == "49"


def test_offline_boundary(shop: Shop) -> None:
    fresh, stale = shop.rider["id"], shop.other_rider["id"]
    seen_seconds_ago(fresh, 59)
    seen_seconds_ago(stale, 61)
    # The search excludes the stale rider before any sweep has run.
    assert online_ids() == {fresh}
    assert remove_offline() == 1
    client = get_redis()
    assert client.zrange(RIDERS_GEO, 0, -1) == client.zrange(RIDERS_LAST_SEEN, 0, -1) == [fresh]
    assert client.exists(rider_location_key(stale))  # tracking can still show the last point
    assert remove_offline() == 0

    assert ping(shop, HERE, shop.other_rider).status_code == 200
    assert online_ids() == {fresh, stale}


def test_going_offline_keeps_the_assignment(shop: Shop) -> None:
    order_id = shop.order_at("READY")["id"]
    shop.assign(order_id)
    seen_seconds_ago(shop.rider["id"], 61)
    remove_offline()
    order = shop.api.get(f"/api/orders/{order_id}", shop.customer).json()
    assert (order["status"], order["rider_id"]) == ("READY", shop.rider["id"])
    with transaction() as session:
        assert session.get_one(Rider, uuid.UUID(shop.rider["id"])).active_order_count == 1


def test_sweeping_many_riders_takes_every_batch() -> None:
    ids = [uuid.uuid4() for _ in range(store.SWEEP_BATCH * 2 + 3)]
    mark_online(Position(i, **HERE) for i in ids)
    get_redis().zadd(RIDERS_LAST_SEEN, {str(i): 1 for i in ids})
    assert remove_offline() == len(ids)
    assert get_redis().zcard(RIDERS_GEO) == 0


def test_sweep_never_removes_a_rider_who_just_pinged() -> None:
    riders = [uuid.uuid4() for _ in range(20)]
    stop = threading.Event()

    def sweep() -> None:
        while not stop.is_set():
            remove_offline()

    with ThreadPoolExecutor(2) as pool:
        sweeps = [pool.submit(sweep) for _ in range(2)]
        try:
            for _ in range(20):
                for rider_id in riders:
                    get_redis().zadd(RIDERS_LAST_SEEN, {str(rider_id): 1})  # stale, then a ping
                    store.record_ping(Position(rider_id, **HERE))
                assert online_ids() == {str(r) for r in riders}
        finally:
            stop.set()
        for result in sweeps:
            result.result()


def test_search_is_nearest_first_within_the_radius() -> None:
    riders = [uuid.uuid4() for _ in range(5)]
    mark_online(
        Position(rider_id, HERE["lat"] + step * 0.01, HERE["lng"])
        for step, rider_id in enumerate(riders)
    )
    found = nearby_online(HERE["lat"], HERE["lng"], 3500, 100)
    assert [r.rider_id for r in found] == riders[:4]  # about 1.1 km apart
    assert [r.distance_m for r in found] == pytest.approx([0, 1112, 2224, 3336], abs=5)

    # Unswept riders must not use up the result limit.
    for rider_id in riders[:2]:
        seen_seconds_ago(rider_id, 61)
    assert [r.rider_id for r in nearby_online(**HERE, radius_m=3500, limit=2)] == riders[2:4]


def test_events_are_published_once(shop: Shop) -> None:
    channel = rider_channel(shop.rider["id"])
    with get_redis().pubsub(ignore_subscribe_messages=True) as listener:
        listener.subscribe(channel)
        listener.get_message(timeout=1)
        ping(shop, HERE | {"accuracy_m": 900})
        seen_seconds_ago(shop.rider["id"], 61)
        remove_offline()
        remove_offline()
        messages = []
        while message := listener.get_message(timeout=0.3):
            messages.append(json.loads(message["data"]))
    location, stale = messages
    assert location["event"] == "location"
    assert location["data"].pop("observed_at_ms") > 1.7e12
    assert location["data"] == {"rider_id": shop.rider["id"], **HERE, "low_accuracy": True}
    assert stale["event"] == "location_stale"
    assert stale["data"]["rider_id"] == shop.rider["id"]


def test_redis_outage_is_reported_and_recovers(shop: Shop, monkeypatch: pytest.MonkeyPatch) -> None:
    started = time.monotonic()
    for module in (access, store):
        with monkeypatch.context() as patch:
            patch.setattr(module, "get_redis", lambda: connect("redis://127.0.0.1:1"))
            response = ping(shop, HERE)
            assert (response.status_code, code(response)) == (503, "LOCATION_UNAVAILABLE")
    assert time.monotonic() - started < 1  # fails fast instead of holding request threads
    assert ping(shop, HERE).status_code == 200
