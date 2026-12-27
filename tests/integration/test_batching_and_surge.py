"""Two orders on one route, and dispatch when riders are short."""

import uuid
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import select

from app.infrastructure.database import transaction
from app.models import Assignment, Order, OrderEvent, Restaurant, Rider, User
from app.modules.dispatch import batching, surge
from app.modules.dispatch.engine import Outcome, dispatch, make_offer
from app.modules.dispatch.recovery import expire_offers
from app.modules.dispatch.surge import is_surging, surging_restaurants
from app.modules.locations.store import NearbyRider, Position, record_ping
from app.modules.tracking.eta import Point
from tests.helpers import NEAR
from tests.integration.conftest import Shop, World
from tests.integration.test_dispatch import (
    METRES,
    accept,
    change,
    city,
    invariants_hold,
    let_expire,
    offers,
    rider,
)

__all__ = ["city", "invariants_hold"]  # fixtures

NORTH = {"delivery_latitude": NEAR["lat"] + 3000 * METRES, "delivery_longitude": NEAR["lng"]}
SAME_ROAD = NORTH | {"delivery_latitude": NEAR["lat"] + 2000 * METRES}
SOUTH = NORTH | {"delivery_latitude": NEAR["lat"] - 3000 * METRES}


def on_a_trip(
    world: World, door: dict[str, float] = NORTH, second: dict[str, float] = SAME_ROAD
) -> uuid.UUID:
    """The last rider takes the first order. Returns that rider."""
    first, other = world.order_ids[:2]
    change(Order, first, **door)
    change(Order, other, **second)
    carrier = world.rider_ids[-1]
    assert make_offer(first, 1, NearbyRider(carrier, 0)) is Outcome.OFFERED
    assert accept(offers(first)[0]) == "ACCEPTED"
    return carrier


def second_offer(world: World) -> tuple[uuid.UUID, uuid.UUID | None]:
    order_id = world.order_ids[1]
    assert dispatch(order_id) is Outcome.OFFERED
    offer = offers(order_id)[-1]
    return offer.rider_id, offer.batched_with_order_id


@pytest.mark.parametrize(
    ("first", "second", "metres"),
    [((3, 0), (2, 0), 0), ((2, 0), (3, 0), 0), ((3, 0), (-3, 0), 6000), ((1, 0), (1, 0), 0)],
)
def test_detour(first: tuple[int, int], second: tuple[int, int], metres: int) -> None:
    def at(km: tuple[int, int]) -> Point:
        return Point(km[0] * 1000 * METRES, km[1] * 1000 * METRES)

    assert batching.detour_m(Point(0, 0), at(first), at(second)) == pytest.approx(metres, abs=1)


def test_second_order_on_the_route_joins_the_trip(city: Callable[..., World]) -> None:
    world = city([100, 200, 900], orders=2)
    carrier = on_a_trip(world)
    assert second_offer(world) == (carrier, world.order_ids[0])
    assert accept(offers(world.order_ids[1])[0]) == "ACCEPTED"
    assert rider(carrier).active_order_count == 2
    with transaction() as session:
        event = session.scalars(
            select(OrderEvent).where(
                OrderEvent.order_id == world.order_ids[1],
                OrderEvent.event_type == "RIDER_ASSIGNED",
            )
        ).one()
        assert event.details and event.details["batched_with"] == str(world.order_ids[0])


@pytest.mark.parametrize(
    "why",
    ["other direction", "already left", "too far", "full", "not accepting", "elsewhere", "off"],
)
def test_otherwise_the_nearest_rider_is_asked(
    city: Callable[..., World], monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    world = city([100, 2500 if why == "too far" else 900], orders=2)
    carrier = on_a_trip(world, second=SOUTH if why == "other direction" else SAME_ROAD)
    if why == "already left":
        with transaction() as session:
            session.scalars(select(Assignment)).one().status = "PICKED_UP"
        change(Order, world.order_ids[0], status="PICKED_UP")
    elif why == "full":
        change(Rider, carrier, capacity=1)
    elif why == "not accepting":
        change(Rider, carrier, is_accepting_orders=False)
    elif why == "elsewhere":
        with transaction() as session:
            owner = User(email="b@example.test", role="RESTAURANT")
            session.add(owner)
            session.flush()
            other = Restaurant(
                user_id=owner.id,
                name="B",
                address_text="B",
                latitude=NEAR["lat"],
                longitude=NEAR["lng"] + 500 * METRES,
                approval_status="APPROVED",
                is_active=True,
            )
            session.add(other)
            session.flush()
            session.get_one(Order, world.order_ids[0]).restaurant_id = other.id
    elif why == "off":
        off = batching.get_settings().model_copy(update={"dispatch_batching_enabled": False})
        monkeypatch.setattr(batching, "get_settings", lambda: off)
    assert second_offer(world) == (world.rider_ids[0], None)


def test_a_rider_who_ignores_the_second_order_is_not_asked_again(
    city: Callable[..., World],
) -> None:
    world = city([100, 900], orders=2)
    carrier = on_a_trip(world)
    assert second_offer(world)[0] == carrier
    let_expire(offers(world.order_ids[1])[0])
    assert expire_offers() == 1
    assert second_offer(world) == (world.rider_ids[0], None)


def test_a_trip_has_at_most_two_orders(city: Callable[..., World]) -> None:
    world = city([100, 900], orders=3, capacity=3)
    carrier = on_a_trip(world)
    second, third = world.order_ids[1:]
    change(Order, third, **SAME_ROAD)
    assert second_offer(world)[0] == carrier
    assert accept(offers(second)[0]) == "ACCEPTED"
    assert batching.partners(third, frozenset(), False) == []


def test_a_rider_who_leaves_during_the_search_is_not_batched(city: Callable[..., World]) -> None:
    world = city([100, 900], orders=2)
    carrier = on_a_trip(world)
    first, second = world.order_ids
    found = batching.partners(second, frozenset(), False)
    assert [(p.rider.rider_id, p.order_id) for p in found] == [(carrier, first)]
    with transaction() as session:
        session.scalars(select(Assignment)).one().status = "PICKED_UP"
    assert make_offer(second, 1, found[0].rider, first) is Outcome.RIDER_BUSY
    assert offers(second) == []


def test_many_orders_cannot_overfill_one_trip(city: Callable[..., World]) -> None:
    world = city([100, 900], orders=9, capacity=2)
    carrier = on_a_trip(world)
    for order_id in world.order_ids[2:]:
        change(Order, order_id, **SAME_ROAD)
    with ThreadPoolExecutor(8) as pool:
        outcomes = Counter(pool.map(dispatch, world.order_ids[1:] * 2))
        assert outcomes[Outcome.OFFERED] == 3  # one more for the carrier, two for the other
        results = Counter(pool.map(accept, [o for o in offers() if o.status == "PENDING"] * 3))
    assert results["ACCEPTED"] == 3
    assert rider(carrier).active_order_count == 2


# Surge


def test_surge_needs_many_orders_and_few_riders(city: Callable[..., World]) -> None:
    world = city([100, 200], orders=5, capacity=2)
    assert is_surging(NEAR["lat"], NEAR["lng"])  # five orders for four places
    assert surging_restaurants() == ["R"]
    assert not is_surging(NEAR["lat"] + 1, NEAR["lng"])  # another part of the city
    change(Rider, world.rider_ids[0], capacity=3)
    assert not is_surging(NEAR["lat"], NEAR["lng"])
    with transaction() as session:  # one place taken by an order already accepted
        session.get_one(Rider, world.rider_ids[0]).active_order_count = 1
    assert is_surging(NEAR["lat"], NEAR["lng"])
    change(Rider, world.rider_ids[0], active_order_count=0)
    change(Rider, world.rider_ids[0], is_accepting_orders=False)
    assert is_surging(NEAR["lat"], NEAR["lng"])
    assert dispatch(world.order_ids[0]) is Outcome.OFFERED  # no longer waiting
    assert not is_surging(NEAR["lat"], NEAR["lng"])


def test_a_surge_reaches_riders_further_away(
    city: Callable[..., World], monkeypatch: pytest.MonkeyPatch
) -> None:
    world = city([10_000, 13_000], orders=5)
    off = surge.get_settings().model_copy(update={"dispatch_surge_enabled": False})
    with monkeypatch.context() as patch:
        patch.setattr(surge, "get_settings", lambda: off)
        assert dispatch(world.order_ids[0]) is Outcome.NO_RIDER
        assert surging_restaurants() == []
    assert dispatch(world.order_ids[1]) is Outcome.OFFERED
    (offer,) = offers()
    assert offer.rider_id == world.rider_ids[0] and offer.is_surge
    assert accept(offer) == "ACCEPTED"


def test_a_surge_allows_a_longer_detour(city: Callable[..., World]) -> None:
    world = city([100, 900], orders=2)
    # 1.5 km further for the later customer.
    aside = NORTH | {"delivery_longitude": NEAR["lng"] + 1700 * METRES}
    on_a_trip(world, second=aside)
    second = world.order_ids[1]
    assert batching.partners(second, frozenset(), False) == []
    (found,) = batching.partners(second, frozenset(), True)
    assert 1000 < found.detour_m <= 2000


def test_the_apps_show_batching(shop: Shop) -> None:
    orders = [shop.order_at("READY") for _ in range(2)]
    shop.assign(orders[0]["id"])
    # Test actors start at random points, and only a rider near the restaurant is batched.
    with transaction() as session:
        pickup = session.get_one(Restaurant, uuid.UUID(shop.restaurant["id"]))
        at = Position(uuid.UUID(shop.rider["id"]), pickup.latitude, pickup.longitude)
    record_ping(at)
    assert dispatch(uuid.UUID(orders[1]["id"])) is Outcome.OFFERED
    board = shop.api.get(f"/api/riders/{shop.rider['id']}/dashboard", shop.rider).json()
    listed = shop.api.get(f"/api/riders/{shop.rider['id']}/offers", shop.rider).json()
    overview = shop.api.get("/api/operations/overview", shop.admin).json()
    assert [o["batched_with_order_id"] for o in board["offers"]] == [orders[0]["id"]]
    assert set(listed["offers"][0]) == {"offer_id", "order_id"}  # exactly as in the brief
    assert (overview["batched_24h"], overview["surging"]) == (0, [])
