"""Codes for handing over the food, and messages between customer and rider."""

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import func, select, update

from app.config import get_settings
from app.infrastructure import limits
from app.infrastructure.database import transaction
from app.models import Order, OrderEvent, Rider, User
from app.modules.orders import messages
from tests.helpers import bearer
from tests.integration.conftest import Shop
from tests.integration.test_ordering import Kitchen


class Trip:
    """A paid order of a signed-in customer, cooked and assigned to a rider."""

    def __init__(self, shop: Shop) -> None:
        kitchen = Kitchen(shop)
        self.shop, self.api = shop, shop.api
        self.customer, self.restaurant, self.rider = kitchen.asha, kitchen.owner, shop.rider
        created = kitchen.order()
        assert created.status_code == 201, created.text
        self.created = created.json()
        self.id = self.created["id"]
        assert self.api.pay(self.created).json()["processed"] is True
        for step in ("ACCEPTED", "READY"):
            assert self.api.status(self.restaurant, self.id, step).status_code == 200

    def assign(self) -> "Trip":
        self.shop.assign(self.id)
        return self

    def seen_by(self, who: dict[str, Any]) -> dict[str, Any]:
        response = self.api.get(f"/api/orders/{self.id}", who)
        assert response.status_code == 200, response.text
        order: dict[str, Any] = response.json()
        return order

    def codes(self) -> tuple[str, str]:
        with transaction() as session:
            order = session.get_one(Order, uuid.UUID(self.id))
            assert order.pickup_code and order.delivery_code
            return order.pickup_code, order.delivery_code

    def post(self, what: str, who: dict[str, Any], **body: Any) -> Any:
        return self.api.client.post(f"/api/orders/{self.id}/{what}", json=body, headers=bearer(who))

    def hand_over(self, code: str, who: dict[str, Any] | None = None) -> Any:
        return self.post("handover", who or self.restaurant, code=code)

    def deliver(self, **body: Any) -> Any:
        return self.post("status", self.rider, status="DELIVERED", **body)

    def picked_up(self) -> "Trip":
        assert self.hand_over(self.codes()[0]).status_code == 200
        return self


@pytest.fixture
def trip(shop: Shop) -> Trip:
    return Trip(shop).assign()


def refused(response: Any) -> str:
    assert response.status_code == 409, response.text
    code: str = response.json()["error"]["code"]
    return code


def wrong(*codes: str) -> str:
    return next(c for c in ("0000", "1111", "2222") if c not in codes)


def test_both_codes_from_kitchen_to_door(trip: Trip) -> None:
    pickup, delivery = trip.codes()
    assert pickup != delivery
    assert refused(trip.post("status", trip.rider, status="PICKED_UP")) == "CODE_REQUIRED"
    assert trip.hand_over(pickup).json()["status"] == "PICKED_UP"
    assert trip.hand_over(pickup).status_code == 200  # repeating it is harmless

    assert refused(trip.deliver()) == "CODE_REQUIRED"
    assert refused(trip.deliver(code=pickup)) == "WRONG_CODE"
    assert trip.deliver(code=delivery).json()["status"] == "DELIVERED"
    assert trip.deliver().status_code == 200
    with transaction() as session:
        steps = session.execute(
            select(OrderEvent.new_status, OrderEvent.actor_type)
            .where(OrderEvent.new_status.in_(("PICKED_UP", "DELIVERED")))
            .order_by(OrderEvent.occurred_at)
        ).all()
        carrying = session.get_one(Rider, uuid.UUID(trip.rider["id"])).active_order_count
    assert [tuple(s) for s in steps] == [("PICKED_UP", "RESTAURANT"), ("DELIVERED", "RIDER")]
    assert carrying == 0


def test_each_code_is_shown_only_to_the_person_who_gives_it(trip: Trip) -> None:
    pickup, delivery = trip.codes()
    assert trip.created["uses_codes"] is True
    everyone = (trip.customer, trip.restaurant, trip.rider, trip.shop.admin)

    def shown() -> list[tuple[Any, Any]]:
        return [(o["pickup_code"], o["delivery_code"]) for o in map(trip.seen_by, everyone)]

    nothing = (None, None)
    assert shown() == [nothing, nothing, (pickup, None), nothing]
    trip.picked_up()
    assert shown() == [(None, delivery), nothing, nothing, nothing]
    assert trip.deliver(code=delivery).status_code == 200
    assert shown() == [nothing] * 4
    for text in (trip.deliver().text, trip.hand_over(wrong(pickup)).text):
        assert delivery not in text.replace(trip.id, "") or '"delivery_code":null' in text


def test_only_the_right_people_can_use_the_codes(trip: Trip) -> None:
    pickup, delivery = trip.codes()
    shop = trip.shop
    for who in (trip.rider, trip.customer, shop.admin, shop.restaurant, shop.other_rider):
        assert trip.hand_over(pickup, who).status_code == 403
    trip.picked_up()
    stranger = trip.post("status", shop.other_rider, status="DELIVERED", code=delivery)
    assert stranger.status_code == 403


def test_wrong_codes_run_out(trip: Trip) -> None:
    pickup, delivery = trip.codes()
    bad = wrong(pickup, delivery)
    answers = [trip.hand_over(bad).json()["error"] for _ in range(5)]
    assert [a["code"] for a in answers] == ["WRONG_CODE"] * 4 + ["CODE_LOCKED"]
    assert [a["details"]["tries_left"] for a in answers[:4]] == [4, 3, 2, 1]
    assert refused(trip.hand_over(pickup)) == "CODE_LOCKED"  # even the right one
    with transaction() as session:
        session.execute(update(Order).values(code_locked_until=func.now() - timedelta(seconds=1)))
    assert refused(trip.hand_over(bad)) == "WRONG_CODE"
    trip.picked_up()
    # The next code starts with all its tries.
    assert trip.deliver(code=bad).json()["error"]["details"]["tries_left"] == 4


def test_guesses_sent_together_are_all_counted(trip: Trip) -> None:
    bad = wrong(*trip.codes())
    with ThreadPoolExecutor(12) as pool:
        answers = [refused(r) for r in pool.map(trip.hand_over, [bad] * 12)]
    assert answers.count("WRONG_CODE") == 4


@pytest.mark.parametrize("bad", ["", "12", "12345", "abcd", "१२३४"])
def test_a_code_is_four_digits(trip: Trip, bad: str) -> None:
    assert trip.hand_over(bad).status_code == 422


def test_nothing_is_handed_over_before_a_rider_has_the_order(shop: Shop) -> None:
    trip = Trip(shop)
    assert refused(trip.hand_over(trip.codes()[0])) == "INVALID_STATE_TRANSITION"


def test_staff_can_finish_an_order_whose_code_is_lost(trip: Trip) -> None:
    for step in ("PICKED_UP", "DELIVERED"):
        assert trip.api.status(trip.shop.admin, trip.id, step).status_code == 200


def test_orders_of_the_evaluation_hook_need_no_codes(shop: Shop) -> None:
    order = shop.order_at("READY")
    shop.assign(order["id"])
    assert order["uses_codes"] is False
    url = f"/api/orders/{order['id']}/handover"
    response = shop.api.client.post(url, json={"code": "0000"}, headers=bearer(shop.restaurant))
    assert refused(response) == "INVALID_STATE_TRANSITION"
    for step in ("PICKED_UP", "DELIVERED"):
        assert shop.api.status(shop.rider, order["id"], step).status_code == 200


def talk(trip: Trip, who: dict[str, Any]) -> Any:
    return trip.api.get(f"/api/orders/{trip.id}/messages", who)


def test_customer_and_rider_write_to_each_other(trip: Trip) -> None:
    with transaction() as session:
        for user_id, name, phone in (
            (uuid.UUID(trip.customer["id"]), "Asha Rao", "+919811111111"),
            (session.get_one(Rider, uuid.UUID(trip.rider["id"])).user_id, "Imran Ali", None),
        ):
            user = session.get_one(User, user_id)
            user.full_name, user.phone = name, phone
    sent = trip.post("messages", trip.customer, text="  Gate 2 <b>please</b>  ")
    assert sent.status_code == 201, sent.text
    assert trip.post("messages", trip.rider, text="OK").status_code == 201

    rider, customer = talk(trip, trip.rider).json(), talk(trip, trip.customer).json()
    assert rider["contact"] == {"name": "Asha", "phone": "+919811111111"}
    assert customer["contact"] == {"name": "Imran", "phone": None}
    assert rider["open"] and customer["open"] and rider["messages"] == customer["messages"]
    assert [(m["sender"], m["text"]) for m in rider["messages"]] == [
        ("CUSTOMER", "Gate 2 <b>please</b>"),
        ("RIDER", "OK"),
    ]
    for text in ("", "   ", "x" * 501):
        assert trip.post("messages", trip.rider, text=text).status_code == 422


def test_nobody_else_can_read_or_write(trip: Trip) -> None:
    shop = trip.shop
    others = (
        trip.restaurant,
        shop.admin,
        shop.other_rider,
        shop.other_customer,
        shop.other_restaurant,
    )
    for who in others:
        assert talk(trip, who).status_code == 403
        assert trip.post("messages", who, text="hi").status_code == 403


def test_the_conversation_lasts_as_long_as_the_delivery(shop: Shop) -> None:
    trip = Trip(shop)
    before = talk(trip, trip.customer).json()
    assert before == {"open": False, "contact": None, "messages": []}
    assert refused(trip.post("messages", trip.customer, text="hi")) == "CHAT_CLOSED"
    assert talk(trip, trip.rider).status_code == 403

    trip.assign()
    assert trip.post("messages", trip.customer, text="hi").status_code == 201
    trip.picked_up()
    assert trip.deliver(code=trip.codes()[1]).status_code == 200
    after = talk(trip, trip.customer).json()
    assert (after["open"], after["contact"], len(after["messages"])) == (False, None, 1)
    assert refused(trip.post("messages", trip.customer, text="hi")) == "CHAT_CLOSED"
    assert talk(trip, trip.rider).status_code == 403  # no way back to the customer


def test_messages_are_limited(trip: Trip, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "rate_limit_enabled", True)
    monkeypatch.setattr(limits, "_paused_until", 0.0)
    monkeypatch.setattr(messages, "PER_MINUTE", 3)
    # Two windows' worth, so a minute that turns over halfway cannot hide the limit.
    answers = [trip.post("messages", trip.rider, text="hi").status_code for _ in range(8)]
    assert answers[:3] == [201] * 3 and 429 in answers
