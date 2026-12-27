"""Routes for the maps, and the kitchen's timer for riders."""

import uuid
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest

from app.config import get_settings
from app.infrastructure.database import transaction
from app.infrastructure.redis import get_redis, rider_location_key
from app.models import Order, Restaurant, Rider
from app.modules.tracking import roads
from tests.helpers import bearer, code
from tests.integration.conftest import Shop

ROAD = [[78.50, 17.40], [78.51, 17.41], [78.52, 17.42]]


def step(kind: str, points: int, way: str | None = None, **more: Any) -> dict[str, Any]:
    does = {"type": kind, **({"modifier": way} if way else {})}
    if "exit" in more:
        does["exit"] = more.pop("exit")
    return {"maneuver": does, "geometry": {"coordinates": [[0, 0]] * points}, **more}


STEPS = [
    step("depart", 2, "left", name="Station Road"),
    step("turn", 2, "sharp right", name="Abids Road"),
    step("arrive", 2, name=""),
]


def spot(shop: Shop, order_id: str) -> tuple[dict[str, float], dict[str, float]]:
    order = shop.api.get(f"/api/orders/{order_id}", shop.customer).json()
    ends = [order["restaurant"], order["delivery_address"]]
    first, second = ({"lat": e["lat"], "lng": e["lng"]} for e in ends)
    return first, second


def move(shop: Shop, lat: float, lng: float) -> None:
    reply = shop.api.client.post(
        f"/api/riders/{shop.rider['id']}/location",
        json={"lat": lat, "lng": lng},
        headers=bearer(shop.rider),
    )
    assert reply.status_code in (200, 202, 204), reply.text


def legs(shop: Shop, order_id: str, actor: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    reply = shop.api.get(f"/api/orders/{order_id}/route", actor or shop.customer)
    assert reply.status_code == 200, reply.text
    found: list[dict[str, Any]] = reply.json()["legs"]
    return found


@pytest.fixture
def routing(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., list[str]]]:
    def install(reply: Callable[[httpx.Request], httpx.Response]) -> list[str]:
        asked: list[str] = []

        def handle(request: httpx.Request) -> httpx.Response:
            asked.append(str(request.url))
            return reply(request)

        client = httpx.Client(transport=httpx.MockTransport(handle))
        monkeypatch.setattr(roads, "get_client", lambda: client)
        return asked

    monkeypatch.setattr(get_settings(), "routing_url", "https://roads.test/")
    monkeypatch.setattr(roads, "_paused_until", 0.0)
    yield install


def good(_: httpx.Request) -> httpx.Response:
    route = {"distance": 3210.4, "geometry": {"coordinates": ROAD}, "legs": [{"steps": STEPS}]}
    return httpx.Response(200, json={"routes": [route]})


def test_the_route_shrinks_as_the_order_moves(shop: Shop) -> None:
    order_id = shop.order_at("READY")["id"]
    kitchen, home = spot(shop, order_id)
    before = legs(shop, order_id)
    assert [leg["to"] for leg in before] == ["CUSTOMER"]
    assert before[0]["points"] == [[*kitchen.values()], [*home.values()]]
    assert before[0]["by_road"] is False

    shop.assign(order_id)
    move(shop, kitchen["lat"] + 0.01, kitchen["lng"])
    both = legs(shop, order_id, shop.rider)
    assert [leg["to"] for leg in both] == ["RESTAURANT", "CUSTOMER"]
    assert abs(both[0]["distance_m"] - 1112) < 5
    shop.api.status(shop.rider, order_id, "PICKED_UP")
    last = legs(shop, order_id)
    assert [leg["to"] for leg in last] == ["CUSTOMER"]
    assert last[0]["points"][0] == [kitchen["lat"] + 0.01, kitchen["lng"]]
    shop.api.status(shop.rider, order_id, "DELIVERED")
    assert legs(shop, order_id) == []


def test_only_people_who_know_the_address_get_the_route(shop: Shop) -> None:
    order_id = shop.order_at("READY")["id"]
    shop.assign(order_id)
    for actor in (shop.restaurant, shop.other_customer, shop.other_rider):
        reply = shop.api.get(f"/api/orders/{order_id}/route", actor)
        assert (reply.status_code, code(reply)) == (403, "FORBIDDEN")


def test_routes_follow_roads_and_are_kept(shop: Shop, routing: Any) -> None:
    asked = routing(good)
    order_id = shop.order_at("READY")["id"]
    kitchen, home = spot(shop, order_id)
    first = legs(shop, order_id)
    assert (first[0]["by_road"], first[0]["distance_m"]) == (True, 3210)
    assert first[0]["points"][1:-1] == [[lat, lng] for lng, lat in ROAD]
    # Counted from the rider: the road's own first point comes after theirs.
    assert first[0]["turns"] == [
        {"at": 2, "turn": "SHARP_RIGHT", "road": "Abids Road", "exit": None}
    ]
    assert legs(shop, order_id) == first  # from the cache, turns included
    assert len(asked) == 1
    ends = f"{kitchen['lng']:.4f},{kitchen['lat']:.4f};{home['lng']:.4f},{home['lat']:.4f}"
    assert asked[0].startswith(f"https://roads.test/route/v1/driving/{ends}?")


@pytest.mark.parametrize(
    "reply",
    [
        lambda _: httpx.Response(503),
        lambda _: httpx.Response(200, text="<html>"),
        lambda _: httpx.Response(200, json={"code": "NoRoute", "routes": []}),
        lambda _: httpx.Response(200, json={"routes": [{"distance": 1}]}),
        lambda _: httpx.Response(
            200, json={"routes": [{"distance": 1, "geometry": {"coordinates": ROAD}, "legs": []}]}
        ),
        lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("slow", request=r)),
    ],
)
def test_a_broken_routing_server_leaves_a_straight_line(
    shop: Shop, routing: Any, reply: Any
) -> None:
    asked = routing(reply)
    order_id = shop.order_at("READY")["id"]
    for _ in range(3):
        assert legs(shop, order_id)[0]["by_road"] is False
    assert len(asked) == 1  # then it is left alone for a while


def test_only_real_turns_are_told() -> None:
    steps = [
        step("depart", 3, "right", name="A"),
        step("new name", 2, "straight", name="B"),
        step("fork", 2, "straight", name="C"),
        step("roundabout", 4, "slight left", name="", exit=2),
        step("exit roundabout", 2, "right", name="D"),
        step("continue", 3, "uturn", name=""),
        step("arrive", 2, "left", name=""),
    ]
    told = [(t.at, t.turn, t.road, t.exit) for t in roads._turns(steps)]
    assert told == [
        (3, "STRAIGHT", "C", None),
        (4, "ROUNDABOUT", "D", 2),
        (8, "UTURN", None, None),
    ]


def test_a_place_without_roads_does_not_stop_other_routes(shop: Shop, routing: Any) -> None:
    asked = routing(lambda _: httpx.Response(400, json={"code": "NoRoute"}))
    order_id = shop.order_at("READY")["id"]
    for _ in range(2):
        assert legs(shop, order_id)[0]["by_road"] is False
    assert len(asked) == 2


def arrivals(shop: Shop) -> list[dict[str, Any]]:
    reply = shop.api.get(f"/api/restaurants/{shop.restaurant['id']}/arrivals", shop.restaurant)
    assert reply.status_code == 200, reply.text
    found: list[dict[str, Any]] = reply.json()["arrivals"]
    return found


def test_the_kitchen_sees_when_the_rider_arrives(shop: Shop) -> None:
    order_id = shop.order_at("READY")["id"]
    kitchen, _ = spot(shop, order_id)
    assert arrivals(shop) == []
    shop.assign(order_id)
    move(shop, kitchen["lat"] + 0.02, kitchen["lng"])
    [far] = arrivals(shop)
    # 2.224 km in a straight line, 1.3 times that by road, at 20 km/h.
    assert abs(far["arrives_in_seconds"] - 520) <= 2
    assert (far["order_id"], far["is_here"]) == (order_id, False)
    move(shop, kitchen["lat"] + 0.0004, kitchen["lng"])
    assert arrivals(shop)[0]["is_here"] is True
    get_redis().hset(rider_location_key(shop.rider["id"]), "received_at_ms", 1)
    [lost] = arrivals(shop)
    assert (lost["arrives_in_seconds"], lost["is_here"]) == (None, False)
    move(shop, kitchen["lat"], kitchen["lng"])
    shop.api.status(shop.rider, order_id, "PICKED_UP")
    assert arrivals(shop) == []
    foreign = shop.api.get(
        f"/api/restaurants/{shop.restaurant['id']}/arrivals", shop.other_restaurant
    )
    assert foreign.status_code == 403


def test_a_nearer_pickup_comes_first(shop: Shop) -> None:
    first, second = shop.order_at("READY")["id"], shop.order_at("READY")["id"]
    kitchen, _ = spot(shop, first)
    other = uuid.UUID(shop.other_restaurant["id"])
    with transaction() as session:
        row = session.get_one(Restaurant, other)
        row.latitude, row.longitude = kitchen["lat"] + 0.01, kitchen["lng"]
        session.get_one(Rider, uuid.UUID(shop.rider["id"])).capacity = 2
    shop.assign(first)
    move(shop, kitchen["lat"] + 0.02, kitchen["lng"])
    direct = arrivals(shop)[0]
    assert direct["collects_elsewhere_first"] is False
    with transaction() as session:
        session.get_one(Order, uuid.UUID(second)).restaurant_id = other
    shop.assign(second)
    [after] = arrivals(shop)
    assert after["collects_elsewhere_first"] is True
    assert abs(after["arrives_in_seconds"] - direct["arrives_in_seconds"] - 180) <= 2
