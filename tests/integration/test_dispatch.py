import threading
import uuid
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import func, select, update

from app.config import get_settings
from app.errors import ConflictError
from app.infrastructure.database import transaction
from app.infrastructure.redis import RIDERS_LAST_SEEN, connect, get_redis
from app.models import Assignment, DispatchOffer, DispatchSession, Order, OutboxEvent, Rider
from app.modules.dispatch import engine, recovery
from app.modules.dispatch.engine import Outcome, dispatch
from app.modules.dispatch.offers import Accepted, accept_offer
from app.modules.dispatch.recovery import expire_offers, find_violations, resume_searches
from app.modules.dispatch.sessions import open_session
from app.modules.locations import store
from app.modules.locations.store import Position, mark_online, remove_offline
from tests.helpers import NEAR, bearer, code
from tests.integration.conftest import Shop, World

METRES = 1 / 111_195  # degrees of latitude


@pytest.fixture(autouse=True)
def invariants_hold() -> Iterator[None]:
    """Whatever a test did, the database must be consistent afterwards."""
    yield
    assert find_violations() == {}


@pytest.fixture
def city(make_world: Callable[..., World]) -> Callable[..., World]:
    """READY orders with dispatch sessions, and riders online at the given distances."""

    def build(distances: Sequence[int], orders: int = 1, capacity: int = 2) -> World:
        world = make_world(riders=len(distances), orders=orders, capacity=capacity)
        with transaction() as session:
            now = session.scalars(select(func.clock_timestamp())).one()
            for order_id in world.order_ids:
                open_session(session, order_id, now)
        mark_online(
            Position(rider_id, NEAR["lat"] + metres * METRES, NEAR["lng"])
            for rider_id, metres in zip(world.rider_ids, distances, strict=True)
        )
        return world

    return build


def offers(order_id: uuid.UUID | None = None) -> list[DispatchOffer]:
    query = select(DispatchOffer).order_by(DispatchOffer.sequence_no)
    if order_id:
        query = query.where(DispatchOffer.order_id == order_id)
    with transaction() as session:
        return list(session.scalars(query))


def state(order_id: uuid.UUID) -> DispatchSession:
    with transaction() as session:
        return session.scalars(
            select(DispatchSession).where(DispatchSession.order_id == order_id)
        ).one()


def rider(rider_id: uuid.UUID) -> Rider:
    with transaction() as session:
        return session.get_one(Rider, rider_id)


def change(model: Any, row_id: uuid.UUID, **values: Any) -> None:
    with transaction() as session:
        session.execute(update(model).where(model.id == row_id).values(values))


def let_expire(offer: DispatchOffer) -> None:
    second = timedelta(seconds=1)
    change(
        DispatchOffer,
        offer.id,
        offered_at=func.clock_timestamp() - 31 * second,
        expires_at=func.clock_timestamp() - second,
    )


def accept(offer: DispatchOffer) -> str:
    """'ACCEPTED' or the conflict code."""
    try:
        result = accept_offer(offer.rider_id, offer.id, rider(offer.rider_id).user_id)
    except ConflictError as error:
        return error.code
    assert isinstance(result, Accepted)
    return "ACCEPTED"


def together(*work: Callable[[], Any]) -> list[Any]:
    """Run everything at the same moment on separate connections."""
    barrier = threading.Barrier(len(work))

    def run(item: Callable[[], Any]) -> Any:
        barrier.wait()
        return item()

    with ThreadPoolExecutor(len(work)) as pool:
        return list(pool.map(run, work))


def retries() -> int:
    with transaction() as session:
        query = select(func.count()).where(OutboxEvent.event_type == "DISPATCH_RETRY")
        return session.scalar(query) or 0


# Choosing a rider


def test_nearest_rider_gets_a_thirty_second_offer(city: Callable[..., World]) -> None:
    world = city([2000, 500, 1000])
    (order_id,) = world.order_ids
    assert dispatch(order_id) is Outcome.OFFERED
    (offer,) = offers()
    assert offer.rider_id == world.rider_ids[1]
    assert offer.distance_m == pytest.approx(500, abs=5)
    assert offer.expires_at - offer.offered_at == timedelta(seconds=30)
    session = state(order_id)
    assert (session.status, session.attempt_count) == ("OFFER_PENDING", 1)
    # An offer is not an assignment: the counter moves only on acceptance.
    assert rider(offer.rider_id).active_order_count == 0


@pytest.mark.parametrize("why", ["full", "disabled", "paused", "offline"])
def test_unavailable_riders_are_skipped(city: Callable[..., World], why: str) -> None:
    world = city([100, 900], orders=2, capacity=1)
    nearest, next_nearest = world.rider_ids
    if why == "full":
        dispatch(world.order_ids[1])
        assert accept(offers()[0]) == "ACCEPTED"
    elif why == "offline":
        get_redis().zadd(RIDERS_LAST_SEEN, {str(nearest): 1})
    else:
        change(
            Rider,
            nearest,
            **{"disabled": {"is_enabled": False}}.get(why, {"is_accepting_orders": False}),
        )
    assert dispatch(world.order_ids[0]) is Outcome.OFFERED
    assert offers(world.order_ids[0])[0].rider_id == next_nearest


def test_radius_widens_within_one_job(city: Callable[..., World]) -> None:
    world = city([7000])
    assert dispatch(world.order_ids[0]) is Outcome.OFFERED


def test_riders_beyond_the_maximum_radius_are_not_asked(city: Callable[..., World]) -> None:
    world = city([9000])
    assert dispatch(world.order_ids[0]) is Outcome.NO_RIDER
    session = state(world.order_ids[0])
    assert (session.status, session.search_round) == ("EXHAUSTED", 2)
    assert session.last_error_code == "NO_ELIGIBLE_CANDIDATE"


def test_search_continues_past_a_full_batch(
    city: Callable[..., World], monkeypatch: pytest.MonkeyPatch
) -> None:
    world = city([100, 200, 300, 400, 500])
    for rider_id in world.rider_ids[:4]:
        change(Rider, rider_id, is_accepting_orders=False)
    small = get_settings().model_copy(update={"dispatch_candidate_batch_size": 2})
    monkeypatch.setattr(engine, "get_settings", lambda: small)
    assert dispatch(world.order_ids[0]) is Outcome.OFFERED
    assert offers()[0].rider_id == world.rider_ids[4]


def test_redis_outage_offers_nothing_and_leaves_the_order_searching(
    city: Callable[..., World], monkeypatch: pytest.MonkeyPatch
) -> None:
    (order_id,) = city([100]).order_ids
    with monkeypatch.context() as patch:
        patch.setattr(store, "get_redis", lambda: connect("redis://127.0.0.1:1"))
        with pytest.raises(RedisConnectionError):
            dispatch(order_id)  # the task retries this
    assert offers() == []
    assert state(order_id).status == "SEARCHING"
    assert dispatch(order_id) is Outcome.OFFERED


# Moving on


def test_unanswered_offers_move_on_then_come_round_again(city: Callable[..., World]) -> None:
    world = city([100, 200])
    (order_id,) = world.order_ids
    asked = []
    for expected_retries in (1, 2):
        assert dispatch(order_id) is Outcome.OFFERED
        assert expire_offers() == 0  # not before the deadline
        offer = offers()[-1]
        asked.append(offer.rider_id)
        let_expire(offer)
        assert expire_offers() == 1
        assert expire_offers() == 0
        assert state(order_id).status == "SEARCHING"
        assert retries() == expected_retries
    assert asked == world.rider_ids

    assert dispatch(order_id) is Outcome.NO_RIDER  # everyone was asked
    assert resume_searches() == 0  # waits five seconds first
    change(DispatchSession, state(order_id).id, next_attempt_at=func.now())
    assert resume_searches() == 1
    assert dispatch(order_id) is Outcome.OFFERED
    last = offers()[-1]
    assert (last.rider_id, last.search_round) == (world.rider_ids[0], 2)
    assert [o.sequence_no for o in offers()] == [1, 2, 3]


def test_a_lost_job_is_sent_again(city: Callable[..., World]) -> None:
    (order_id,) = city([100]).order_ids
    assert resume_searches() == 0
    change(DispatchSession, state(order_id).id, next_attempt_at=func.now())
    assert sum(together(*[resume_searches] * 4)) == 1
    assert retries() == 1


def test_expiry_checks_again_after_waiting_for_the_lock(city: Callable[..., World]) -> None:
    """The offer may have been answered between listing overdue offers and locking this one."""
    (order_id,) = city([100]).order_ids
    dispatch(order_id)
    (offer,) = offers()
    assert recovery._expire(offer.id, order_id) is False  # not due yet
    assert accept(offer) == "ACCEPTED"
    let_expire(offer)
    assert recovery._expire(offer.id, order_id) is False  # already answered
    assert offers()[0].status == "ACCEPTED"
    change(DispatchOffer, offer.id, expires_at=func.clock_timestamp() + timedelta(seconds=30))


# Accepting


def test_accepting_assigns_the_order(city: Callable[..., World]) -> None:
    world = city([100])
    (order_id,) = world.order_ids
    dispatch(order_id)
    assert accept(offers()[0]) == "ACCEPTED"
    assert rider(world.rider_ids[0]).active_order_count == 1
    assert state(order_id).status == "ASSIGNED"
    with transaction() as session:
        assignment = session.scalars(select(Assignment)).one()
        assert (assignment.rider_id, assignment.status) == (world.rider_ids[0], "ASSIGNED")
        assert session.get_one(Order, order_id).status == "READY"
        events = session.scalars(select(OutboxEvent.event_type)).all()
    assert events == ["RIDER_ASSIGNED"]
    assert dispatch(order_id) is Outcome.NOT_NEEDED


def test_accepting_after_the_deadline_is_refused_and_the_search_goes_on(
    city: Callable[..., World],
) -> None:
    world = city([100, 200])
    (order_id,) = world.order_ids
    dispatch(order_id)
    late = offers()[0]
    let_expire(late)
    # Refused by the deadline itself, before any background job has noticed.
    assert accept(late) == "OFFER_EXPIRED"
    assert offers()[0].status == "EXPIRED"
    assert retries() == 1
    dispatch(order_id)
    assert accept(late) == "OFFER_EXPIRED"
    assert accept(offers()[1]) == "ACCEPTED"
    assert rider(late.rider_id).active_order_count == 0


@pytest.mark.parametrize(
    ("change_rider", "expected"),
    [
        ({"is_enabled": False}, "RIDER_UNAVAILABLE"),
        ({"is_accepting_orders": False}, "RIDER_UNAVAILABLE"),
    ],
)
def test_rider_who_became_unavailable_cannot_accept(
    city: Callable[..., World], change_rider: dict[str, bool], expected: str
) -> None:
    world = city([100])
    dispatch(world.order_ids[0])
    change(Rider, world.rider_ids[0], **change_rider)
    assert accept(offers()[0]) == expected
    assert offers()[0].status == "REJECTED"
    assert state(world.order_ids[0]).status == "SEARCHING"


def test_rider_who_went_quiet_can_still_accept(city: Callable[..., World]) -> None:
    world = city([100])
    dispatch(world.order_ids[0])
    get_redis().zadd(RIDERS_LAST_SEEN, {str(world.rider_ids[0]): 1})
    remove_offline()
    assert accept(offers()[0]) == "ACCEPTED"


# Races


def test_duplicate_jobs_make_one_offer(city: Callable[..., World]) -> None:
    (order_id,) = city([100, 200, 300]).order_ids
    outcomes = together(*[lambda: dispatch(order_id)] * 8)
    assert Counter(outcomes) == {Outcome.OFFERED: 1, Outcome.NOT_NEEDED: 7}
    assert len(offers()) == 1


def test_one_free_slot_gets_one_offer(city: Callable[..., World]) -> None:
    world = city([100], orders=6, capacity=1)
    outcomes = together(*[lambda o=o: dispatch(o) for o in world.order_ids])
    assert Counter(outcomes) == {Outcome.OFFERED: 1, Outcome.NO_RIDER: 5}


def test_repeated_taps_assign_once(city: Callable[..., World]) -> None:
    world = city([100])
    dispatch(world.order_ids[0])
    (offer,) = offers()
    results = together(*[lambda: accept(offer)] * 8)
    assert Counter(results) == {"ACCEPTED": 1, "OFFER_NOT_AVAILABLE": 7}
    assert rider(offer.rider_id).active_order_count == 1


def test_late_and_current_riders_race(city: Callable[..., World]) -> None:
    world = city([100, 200], orders=10, capacity=10)
    for order_id in world.order_ids:
        dispatch(order_id)
        late = offers(order_id)[0]
        let_expire(late)
        expire_offers()
        dispatch(order_id)
        current = offers(order_id)[1]
        assert late.rider_id != current.rider_id
        results = together(lambda late=late: accept(late), lambda now=current: accept(now))
        assert results == ["OFFER_EXPIRED", "ACCEPTED"]


def test_two_orders_race_for_the_last_slot(city: Callable[..., World]) -> None:
    world = city([100], orders=2, capacity=2)
    for order_id in world.order_ids:
        dispatch(order_id)
    change(Rider, world.rider_ids[0], capacity=1)  # both offers are already open
    results = together(*[lambda o=o: accept(o) for o in offers()])
    assert sorted(results) == ["ACCEPTED", "RIDER_CAPACITY_REACHED"]
    assert sorted(state(o).status for o in world.order_ids) == ["ASSIGNED", "SEARCHING"]


def test_accepting_races_the_deadline(city: Callable[..., World]) -> None:
    world = city([100], orders=24, capacity=24)
    seen = Counter[str]()
    left_ms = 8.0  # follows the speed of this machine, so that the race stays close on any
    for order_id in world.order_ids:
        dispatch(order_id)
        (offer,) = offers(order_id)
        now = func.clock_timestamp()
        change(
            DispatchOffer,
            offer.id,
            offered_at=now - timedelta(seconds=30),
            expires_at=now + timedelta(milliseconds=left_ms),
        )
        result, *_ = together(lambda offer=offer: accept(offer), *[expire_offers] * 2)
        expire_offers()
        final = offers(order_id)[0].status
        assert (result, final) in {("ACCEPTED", "ACCEPTED"), ("OFFER_EXPIRED", "EXPIRED")}
        seen[final] += 1
        left_ms *= 0.6 if final == "ACCEPTED" else 1.6
    assert len(seen) == 2, f"the race always went one way: {seen}"


def test_accepting_races_cancellation(shop: Shop) -> None:
    for _ in range(12):
        order_id = shop.order_at("READY")["id"]
        assert dispatch(uuid.UUID(order_id)) is Outcome.OFFERED
        (offer,) = offers(uuid.UUID(order_id))
        result, cancelled = together(
            lambda offer=offer: accept(offer),
            lambda order_id=order_id: shop.api.status(shop.restaurant, order_id, "CANCELLED"),
        )
        assert result in {"ACCEPTED", "OFFER_NOT_AVAILABLE"}
        assert cancelled.status_code == 200
        assert rider(offer.rider_id).active_order_count == 0
        assert dispatch(uuid.UUID(order_id)) is Outcome.NOT_NEEDED


def test_a_burst_fills_every_slot_and_no_more(city: Callable[..., World]) -> None:
    world = city([100 + 50 * n for n in range(15)], orders=40, capacity=2)
    with ThreadPoolExecutor(8) as pool:
        jobs = world.order_ids * 2  # every job delivered twice
        outcomes = Counter(pool.map(dispatch, jobs))
        assert outcomes[Outcome.OFFERED] == 30
        assert max(Counter(o.rider_id for o in offers()).values()) == 2
        results = Counter(pool.map(accept, offers() * 3))
    assert results == {"ACCEPTED": 30, "OFFER_NOT_AVAILABLE": 60}
    assert {rider(r).active_order_count for r in world.rider_ids} == {2}
    assert Counter(state(o).status for o in world.order_ids)["ASSIGNED"] == 30


# API


def test_an_order_is_delivered_through_the_api(shop: Shop) -> None:
    order_id = shop.order_at("READY")["id"]
    dispatch(uuid.UUID(order_id))
    (offer,) = offers()
    chosen = shop.rider if shop.rider["id"] == str(offer.rider_id) else shop.other_rider
    path = f"/api/riders/{chosen['id']}/offers"
    listed = shop.api.get(path, chosen)
    assert listed.status_code == 200
    assert listed.json() == {"offers": [{"offer_id": str(offer.id), "order_id": order_id}]}

    accepted = shop.api.client.post(f"{path}/{offer.id}/accept", headers=bearer(chosen))
    assert accepted.status_code == 200, accepted.text
    body = accepted.json()
    assert uuid.UUID(body.pop("assignment_id"))
    assert body == {"offer_id": str(offer.id), "order_id": order_id, "status": "ACCEPTED"}
    assert shop.api.get(path, chosen).json() == {"offers": []}
    again = shop.api.client.post(f"{path}/{offer.id}/accept", headers=bearer(chosen))
    assert (again.status_code, code(again)) == (409, "OFFER_NOT_AVAILABLE")

    order = shop.api.get(f"/api/orders/{order_id}", shop.customer).json()
    assert (order["status"], order["rider_id"]) == ("READY", chosen["id"])
    for status in ("PICKED_UP", "DELIVERED"):
        assert shop.api.status(chosen, order_id, status).status_code == 200
    assert rider(offer.rider_id).active_order_count == 0


def test_only_the_offered_rider_can_see_or_accept(shop: Shop) -> None:
    dispatch(uuid.UUID(shop.order_at("READY")["id"]))
    (offer,) = offers()
    pair = (shop.rider, shop.other_rider)
    owner, stranger = pair if pair[0]["id"] == str(offer.rider_id) else pair[::-1]
    own_path = f"/api/riders/{owner['id']}/offers"
    for actor in (stranger, shop.customer, shop.restaurant, shop.admin):
        assert shop.api.get(own_path, actor).status_code == 403
        response = shop.api.client.post(f"{own_path}/{offer.id}/accept", headers=bearer(actor))
        assert (response.status_code, code(response)) == (403, "FORBIDDEN")
    assert shop.api.client.get(own_path).status_code == 401

    path = f"/api/riders/{stranger['id']}/offers"
    assert shop.api.get(path, stranger).json() == {"offers": []}
    for offer_id in (offer.id, uuid.uuid4()):
        response = shop.api.client.post(f"{path}/{offer_id}/accept", headers=bearer(stranger))
        assert (response.status_code, code(response)) == (404, "OFFER_NOT_FOUND")
    assert offers()[0].status == "PENDING"


def test_expired_offers_are_not_listed(shop: Shop) -> None:
    dispatch(uuid.UUID(shop.order_at("READY")["id"]))
    (offer,) = offers()
    let_expire(offer)
    for actor in (shop.rider, shop.other_rider):
        assert shop.api.get(f"/api/riders/{actor['id']}/offers", actor).json() == {"offers": []}


def test_broken_invariants_are_reported(city: Callable[..., World]) -> None:
    (rider_id,) = city([100]).rider_ids
    change(Rider, rider_id, active_order_count=1)
    assert find_violations() == {"wrong_active_order_count": 1}
    change(Rider, rider_id, active_order_count=0)
