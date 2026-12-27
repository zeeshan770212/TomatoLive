import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.infrastructure.database import transaction
from app.models import Assignment, DispatchOffer, DispatchSession, OrderEvent, OutboxEvent, Rider
from tests.helpers import code
from tests.integration.conftest import Shop


def outbox(event_type: str) -> int:
    with transaction() as session:
        query = select(func.count()).where(OutboxEvent.event_type == event_type)
        return session.scalar(query) or 0


def active_orders(shop: Shop) -> int:
    with transaction() as session:
        return session.get_one(Rider, uuid.UUID(shop.rider["id"])).active_order_count


def test_full_lifecycle(shop: Shop) -> None:
    order_id = shop.order_at("DELIVERED")["id"]
    order = shop.api.get(f"/api/orders/{order_id}", shop.customer).json()
    assert order["status"] == "DELIVERED"
    times = [order[f"{s}_at"] for s in ("created", "accepted", "ready", "picked_up", "delivered")]
    assert times == sorted(times)
    assert active_orders(shop) == 0
    with transaction() as session:
        assert session.scalars(select(Assignment.status)).one() == "COMPLETED"
        history = session.execute(
            select(OrderEvent.previous_status, OrderEvent.new_status, OrderEvent.actor_type)
            .where(OrderEvent.event_type == "STATUS_CHANGED")
            .order_by(OrderEvent.occurred_at)
        ).all()
    assert [tuple(row) for row in history] == [
        ("PLACED", "ACCEPTED", "RESTAURANT"),
        ("ACCEPTED", "READY", "RESTAURANT"),
        ("READY", "PICKED_UP", "RIDER"),
        ("PICKED_UP", "DELIVERED", "RIDER"),
    ]


def test_acceptance_requires_payment(shop: Shop) -> None:
    order = shop.order()
    response = shop.api.status(shop.restaurant, order["id"], "ACCEPTED")
    assert (response.status_code, code(response)) == (409, "PAYMENT_REQUIRED")
    shop.api.pay(order)
    assert shop.api.status(shop.restaurant, order["id"], "ACCEPTED").status_code == 200


def test_ready_records_dispatch_work_without_doing_it(shop: Shop) -> None:
    shop.order_at("READY")
    assert outbox("ORDER_READY") == 1
    with transaction() as session:
        dispatch = session.scalars(select(DispatchSession)).one()
        assert (dispatch.status, dispatch.search_round) == ("SEARCHING", 1)
        assert session.scalar(select(DispatchOffer)) is None


@pytest.mark.parametrize(
    ("at", "actor", "requested"),
    [
        ("PLACED", "restaurant", "READY"),
        ("PLACED", "restaurant", "DELIVERED"),
        ("READY", "restaurant", "ACCEPTED"),
        ("ACCEPTED", "customer", "CANCELLED"),
        ("PICKED_UP", "admin", "CANCELLED"),
        ("DELIVERED", "rider", "PICKED_UP"),
        ("DELIVERED", "admin", "CANCELLED"),
    ],
)
def test_illegal_moves_change_nothing(shop: Shop, at: str, actor: str, requested: str) -> None:
    order_id = shop.order_at(at)["id"]
    before = shop.api.get(f"/api/orders/{order_id}", shop.admin).json()
    response = shop.api.status(getattr(shop, actor), order_id, requested)
    assert (response.status_code, code(response)) == (409, "INVALID_STATE_TRANSITION")
    assert response.json()["error"]["details"]["current_status"] == at
    assert shop.api.get(f"/api/orders/{order_id}", shop.admin).json() == before


def test_wrong_actors_are_forbidden(shop: Shop) -> None:
    placed = shop.order_at("PLACED")["id"]
    for actor in (shop.customer, shop.other_restaurant, shop.rider):
        response = shop.api.status(actor, placed, "ACCEPTED")
        assert (response.status_code, code(response)) == (403, "FORBIDDEN")

    ready = shop.order_at("READY")["id"]
    assert shop.api.status(shop.rider, ready, "PICKED_UP").status_code == 403
    shop.assign(ready)
    for actor in (shop.other_rider, shop.restaurant, shop.customer):
        assert shop.api.status(actor, ready, "PICKED_UP").status_code == 403
    assert shop.api.status(shop.rider, ready, "CANCELLED").status_code == 403


def test_unknown_statuses_are_rejected(shop: Shop) -> None:
    order_id = shop.order()["id"]
    for status in ("PLACED", "ready", "LOST", ""):
        assert shop.api.status(shop.restaurant, order_id, status).status_code == 422
    assert shop.api.status(shop.restaurant, str(uuid.uuid4()), "READY").status_code == 404


def test_repeating_a_status_has_no_effect(shop: Shop) -> None:
    order_id = shop.order_at("DELIVERED")["id"]
    before = shop.api.get(f"/api/orders/{order_id}", shop.rider).json()
    response = shop.api.status(shop.rider, order_id, "DELIVERED")
    assert (response.status_code, response.json()) == (200, before)
    assert (active_orders(shop), outbox("ORDER_DELIVERED")) == (0, 1)


@pytest.mark.parametrize(
    ("start", "actor", "status"),
    [("ACCEPTED", "restaurant", "READY"), ("PICKED_UP", "rider", "DELIVERED")],
)
def test_concurrent_repeats_apply_once(shop: Shop, start: str, actor: str, status: str) -> None:
    order_id = shop.order_at(start)["id"]
    with ThreadPoolExecutor(8) as pool:
        responses = list(
            pool.map(lambda _: shop.api.status(getattr(shop, actor), order_id, status), range(8))
        )
    assert {r.status_code for r in responses} == {200}
    assert outbox(f"ORDER_{status}") == 1
    assert active_orders(shop) == 0


def test_customer_cancels_unpaid_order(shop: Shop) -> None:
    order_id = shop.order()["id"]
    response = shop.api.status(shop.customer, order_id, "CANCELLED", reason="Changed my mind")
    assert response.status_code == 200
    assert response.json()["cancellation_reason"] == "Changed my mind"
    assert (outbox("ORDER_CANCELLED"), outbox("REFUND_REQUIRED")) == (1, 0)
    assert shop.api.status(shop.customer, order_id, "CANCELLED").status_code == 200
    assert outbox("ORDER_CANCELLED") == 1


def test_cancelling_during_an_offer_closes_it(shop: Shop) -> None:
    order_id = shop.order_at("READY")["id"]
    now = datetime.now(UTC)
    with transaction() as session:
        session.add(
            DispatchOffer(
                order_id=uuid.UUID(order_id),
                rider_id=uuid.UUID(shop.rider["id"]),
                search_round=1,
                sequence_no=1,
                offered_at=now,
                expires_at=now + timedelta(seconds=30),
            )
        )
    assert shop.api.status(shop.restaurant, order_id, "CANCELLED").status_code == 200
    with transaction() as session:
        assert session.scalars(select(DispatchOffer.status)).one() == "CANCELLED"
        assert session.scalars(select(DispatchSession.status)).one() == "CANCELLED"
    assert outbox("REFUND_REQUIRED") == 1


def test_cancelling_after_assignment_frees_the_rider_once(shop: Shop) -> None:
    order_id = shop.order_at("READY")["id"]
    shop.assign(order_id)
    assert active_orders(shop) == 1
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(lambda _: shop.api.status(shop.restaurant, order_id, "CANCELLED"), range(6)))
    assert active_orders(shop) == 0
    with transaction() as session:
        assert session.scalars(select(Assignment.status)).one() == "CANCELLED"


def test_pickup_and_cancellation_race_has_one_winner(shop: Shop) -> None:
    for _ in range(5):
        order_id = shop.order_at("READY")["id"]
        shop.assign(order_id)
        with ThreadPoolExecutor(2) as pool:
            pickup = pool.submit(shop.api.status, shop.rider, order_id, "PICKED_UP")
            cancel = pool.submit(shop.api.status, shop.restaurant, order_id, "CANCELLED")
        assert sorted((pickup.result().status_code, cancel.result().status_code)) == [200, 409]
        order = shop.api.get(f"/api/orders/{order_id}", shop.admin).json()
        won = "PICKED_UP" if pickup.result().status_code == 200 else "CANCELLED"
        assert order["status"] == won
        if won == "PICKED_UP":
            assert shop.api.status(shop.rider, order_id, "DELIVERED").status_code == 200
        assert active_orders(shop) == 0


def test_admin_override_is_recorded(shop: Shop) -> None:
    order_id = shop.order_at("PLACED")["id"]
    assert shop.api.status(shop.admin, order_id, "ACCEPTED").status_code == 200
    assert shop.api.status(shop.admin, order_id, "READY").status_code == 200
    unassigned = shop.api.status(shop.admin, order_id, "PICKED_UP")
    assert (unassigned.status_code, code(unassigned)) == (409, "RIDER_UNAVAILABLE")
    with transaction() as session:
        events = session.scalars(select(OrderEvent).where(OrderEvent.actor_type == "ADMIN")).all()
    assert [e.details for e in events] == [
        {"admin_override": True, "preparation_minutes": 20},
        {"admin_override": True},
    ]
    assert {str(e.actor_user_id) for e in events} == {shop.admin["id"]}
