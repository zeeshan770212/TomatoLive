"""No order waits for ever: declining, promised times, and timeouts."""

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select, text

from app.infrastructure.database import transaction
from app.models import (
    Assignment,
    DispatchOffer,
    DispatchSession,
    OrderEvent,
    OutboxEvent,
    Rider,
    User,
)
from app.modules.dispatch.engine import dispatch
from app.modules.orders.timeouts import cancel_overdue
from tests.helpers import code
from tests.integration.conftest import Shop


def age(order_id: str, minutes: float) -> None:
    """As if everything about the order had happened this much earlier."""
    shift = {"id": order_id, "by": timedelta(minutes=minutes)}
    columns = ("created_at", "accepted_at", "ready_by", "ready_at", "picked_up_at")
    moved = ", ".join(f"{c} = {c} - :by" for c in columns)
    with transaction() as session:
        session.execute(text(f"UPDATE orders SET {moved} WHERE id = :id"), shift)
        session.execute(
            text("UPDATE payments SET succeeded_at = succeeded_at - :by WHERE order_id = :id"),
            shift,
        )


def read(shop: Shop, order_id: str) -> dict[str, Any]:
    body: dict[str, Any] = shop.api.get(f"/api/orders/{order_id}", shop.customer).json()
    return body


def refunds() -> int:
    with transaction() as session:
        query = select(func.count()).where(OutboxEvent.event_type == "REFUND_REQUIRED")
        return session.scalar(query) or 0


def test_a_restaurant_declines_a_new_order(shop: Shop) -> None:
    order_id = shop.order_at("PLACED")["id"]
    assert shop.api.status(shop.other_restaurant, order_id, "CANCELLED").status_code == 403
    reply = shop.api.status(shop.restaurant, order_id, "CANCELLED", reason="Out of paneer")
    assert reply.status_code == 200
    order = read(shop, order_id)
    assert (order["status"], order["cancelled_by"]) == ("CANCELLED", "RESTAURANT")
    assert order["cancellation_reason"] == "Out of paneer"
    assert refunds() == 1
    late = shop.api.status(shop.restaurant, order_id, "ACCEPTED")
    assert (late.status_code, code(late)) == (409, "INVALID_STATE_TRANSITION")


def promised(order: dict[str, Any]) -> float:
    accepted, ready_by = (datetime.fromisoformat(order[k]) for k in ("accepted_at", "ready_by"))
    return (ready_by - accepted).total_seconds() / 60


def test_accepting_promises_a_time(shop: Shop) -> None:
    first, second = shop.order_at("PLACED")["id"], shop.order_at("PLACED")["id"]
    assert read(shop, first)["ready_by"] is None
    path = f"/api/restaurants/{shop.restaurant['id']}"
    headers = {"Authorization": f"Bearer {shop.restaurant['token']}"}
    changed = shop.api.client.patch(path, json={"preparation_minutes": 35}, headers=headers)
    assert changed.json()["preparation_minutes"] == 35
    for bad in (0, 181, "20", 2.5):
        reply = shop.api.client.patch(path, json={"preparation_minutes": bad}, headers=headers)
        assert reply.status_code == 422
        reply = shop.api.status(shop.restaurant, first, "ACCEPTED", preparation_minutes=bad)
        assert reply.status_code == 422

    shop.api.status(shop.restaurant, first, "ACCEPTED")
    shop.api.status(shop.restaurant, second, "ACCEPTED", preparation_minutes=10)
    assert promised(read(shop, first)) == 35
    assert promised(read(shop, second)) == 10
    # Repeating the request does not move the promise.
    shop.api.status(shop.restaurant, second, "ACCEPTED", preparation_minutes=90)
    assert promised(read(shop, second)) == 10


@pytest.mark.parametrize(
    ("at", "minutes", "cancelled", "reason", "refund"),
    [
        (None, 14, False, None, 0),
        (None, 16, True, "The payment was not completed in time.", 0),
        ("PLACED", 9, False, None, 0),
        ("PLACED", 11, True, "The restaurant did not respond in time.", 1),
        ("ACCEPTED", 79, False, None, 0),  # 20 minutes promised, and 60 of grace
        ("ACCEPTED", 81, True, "The restaurant could not finish the food in time.", 1),
        ("READY", 44, False, None, 0),
        ("READY", 46, True, "No rider was available to collect the food.", 1),
        ("PICKED_UP", 600, False, None, 0),
        ("DELIVERED", 600, False, None, 0),
    ],
)
def test_each_wait_has_a_limit(
    shop: Shop, at: str | None, minutes: int, cancelled: bool, reason: str | None, refund: int
) -> None:
    order_id = (shop.order_at(at) if at else shop.order())["id"]
    age(order_id, minutes)
    assert cancel_overdue() == int(cancelled)
    assert cancel_overdue() == 0
    order = read(shop, order_id)
    assert (order["status"] == "CANCELLED") is cancelled
    assert order["cancellation_reason"] == reason
    assert order["cancelled_by"] == ("SYSTEM" if cancelled else None)
    assert refunds() == refund
    if cancelled:
        with transaction() as session:
            event = session.scalars(
                select(OrderEvent).where(OrderEvent.event_type == "ORDER_CANCELLED")
            ).one()
        assert (event.actor_type, event.actor_user_id) == ("SYSTEM", None)
        assert event.details == {"timed_out": True, "reason": reason}


def test_payment_restarts_the_clock(shop: Shop) -> None:
    order = shop.order()
    age(order["id"], 14)
    shop.api.pay(order)
    age(order["id"], 9)
    assert cancel_overdue() == 0
    age(order["id"], 2)
    assert cancel_overdue() == 1


def test_a_rider_on_the_way_is_never_timed_out(shop: Shop) -> None:
    order_id = shop.order_at("READY")["id"]
    shop.assign(order_id)
    age(order_id, 600)
    assert cancel_overdue() == 0
    assert read(shop, order_id)["status"] == "READY"


def test_giving_up_on_a_rider_closes_the_open_offer(shop: Shop) -> None:
    order_id = shop.order_at("READY")["id"]
    assert dispatch(uuid.UUID(order_id)) == "offered"
    age(order_id, 46)
    assert cancel_overdue() == 1
    with transaction() as session:
        offer = session.scalars(select(DispatchOffer)).one()
        assert (offer.status, session.scalar(select(DispatchSession.status))) == (
            "CANCELLED",
            "CANCELLED",
        )
        rider_id, offer_id = offer.rider_id, offer.id
    actor = shop.rider if str(rider_id) == shop.rider["id"] else shop.other_rider
    reply = shop.api.client.post(
        f"/api/riders/{rider_id}/offers/{offer_id}/accept",
        headers={"Authorization": f"Bearer {actor['token']}"},
    )
    assert (reply.status_code, code(reply)) == (409, "OFFER_NOT_AVAILABLE")


def test_accepting_and_timing_out_at_once_has_one_winner(shop: Shop) -> None:
    won = set()
    for _ in range(12):
        order_id = shop.order_at("PLACED")["id"]
        age(order_id, 11)
        before = refunds()
        with ThreadPoolExecutor(3) as pool:
            sweeps = [pool.submit(cancel_overdue) for _ in range(2)]
            accept = pool.submit(shop.api.status, shop.restaurant, order_id, "ACCEPTED")
        accepted = accept.result().status_code == 200
        assert sum(s.result() for s in sweeps) == int(not accepted)
        assert read(shop, order_id)["status"] == ("ACCEPTED" if accepted else "CANCELLED")
        assert refunds() - before == int(not accepted)
        won.add(accepted)
    assert won  # which side wins is up to the scheduler; that there is one winner is not


def test_a_rider_accepting_and_a_timeout_at_once_keep_capacity_right(shop: Shop) -> None:
    for _ in range(8):
        order_id = shop.order_at("READY")["id"]
        dispatch(uuid.UUID(order_id))
        age(order_id, 46)
        with transaction() as session:
            offer = session.scalars(
                select(DispatchOffer).where(DispatchOffer.order_id == uuid.UUID(order_id))
            ).one()
        actor = shop.rider if str(offer.rider_id) == shop.rider["id"] else shop.other_rider
        with ThreadPoolExecutor(2) as pool:
            sweep = pool.submit(cancel_overdue)
            accept = pool.submit(
                shop.api.client.post,
                f"/api/riders/{offer.rider_id}/offers/{offer.id}/accept",
                headers={"Authorization": f"Bearer {actor['token']}"},
            )
        accepted = accept.result().status_code == 200
        assert sweep.result() == int(not accepted)
        with transaction() as session:
            held = session.scalar(select(func.sum(Rider.active_order_count)))
            active = session.scalar(
                select(func.count()).where(Assignment.status.in_(("ASSIGNED", "PICKED_UP")))
            )
        assert held == active
        if accepted:
            shop.api.status(shop.admin, order_id, "CANCELLED")


def test_paying_after_a_timeout_is_refunded(shop: Shop) -> None:
    order = shop.order()
    age(order["id"], 16)
    cancel_overdue()
    assert refunds() == 0
    assert shop.api.pay(order).json()["processed"] is True
    assert refunds() == 1
    assert read(shop, order["id"])["status"] == "CANCELLED"


def test_orders_come_in_pages_that_do_not_shift(shop: Shop) -> None:
    placed = [shop.order()["id"] for _ in range(7)]
    with transaction() as session:  # the same moment, so the ID has to break the tie
        session.execute(text("UPDATE orders SET created_at = now() - interval '1 minute'"))
    seen: list[str] = []
    after = ""
    for expected_more in (True, True, False):
        body = shop.api.get(f"/api/orders?limit=3{after}", shop.customer).json()
        assert body["has_more"] is expected_more
        seen += [o["id"] for o in body["orders"]]
        after = f"&after={seen[-1]}"
        shop.order()  # a new order must not push old ones onto the next page
    assert sorted(seen) == sorted(placed)
    foreign = shop.api.get(f"/api/orders?after={placed[0]}", shop.other_customer)
    assert (foreign.status_code, code(foreign)) == (404, "ORDER_NOT_FOUND")
    assert shop.api.get("/api/orders?after=x", shop.customer).status_code == 422


def test_support_explains_waiting_and_cancelling(shop: Shop) -> None:
    order_id = shop.order_at("PLACED")["id"]
    shop.api.status(shop.restaurant, order_id, "ACCEPTED", preparation_minutes=12)

    def ask(question: str) -> str:
        reply = shop.api.client.post(
            "/api/support/ask",
            json={"order_id": order_id, "question": question},
            headers={"Authorization": f"Bearer {shop.customer['token']}"},
        )
        answer: str = reply.json()["answer"]
        return answer

    assert "ready in about 12 minutes" in ask("Where is my order?")
    age(order_id, 90)
    cancel_overdue()
    assert "cancelled automatically" in ask("Where is my order?")


def test_staff_lists_come_in_pages(shop: Shop) -> None:
    with transaction() as session:
        session.add_all(
            User(email=f"c{n}@example.test", role="CUSTOMER", full_name=f"Customer {n}")
            for n in range(5)
        )
    seen: list[str] = []
    for offset, more in ((0, True), (2, True), (4, False)):
        body = shop.api.get(f"/api/staff/customers?limit=2&offset={offset}", shop.admin).json()
        assert body["has_more"] is more
        seen += [a["email"] for a in body["accounts"]]
    assert sorted(seen) == [f"c{n}@example.test" for n in range(5)]
    assert shop.api.get("/api/staff/audit", shop.admin).json() == {"entries": [], "has_more": False}
