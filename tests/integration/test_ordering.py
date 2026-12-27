"""Sizes and add-ons, the bill, and coupons, as signed-in customers meet them."""

import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.config import get_settings
from app.infrastructure import limits
from app.infrastructure.database import transaction
from app.models import AuthSession, MenuItem, User
from app.modules.auth.security import create_token
from app.modules.pricing import coupons
from tests.helpers import NEAR, Api, bearer, code
from tests.integration.conftest import Shop
from tests.integration.test_storefront import restaurant

DOOR = {"address": "Flat 2", "lat": NEAR["lat"] + 1 / 111.2, "lng": NEAR["lng"]}  # 1 km
FAR_DOOR = DOOR | {"lat": NEAR["lat"] + 2.5 / 111.2}


def customer() -> dict[str, Any]:
    with transaction() as session:
        user = User(email=f"{uuid.uuid4()}@example.test", role="CUSTOMER")
        session.add(user)
        session.flush()
        sign_in = AuthSession(
            user_id=user.id,
            token_hash=uuid.uuid4().hex * 2,
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
        session.add(sign_in)
        session.flush()
        token = create_token(user.id, "CUSTOMER", timedelta(minutes=5), sign_in.id)
        return {"id": str(user.id), "token": token}


class Kitchen:
    """A restaurant with a ₹200 biryani, and one signed-in customer."""

    def __init__(self, shop: Shop) -> None:
        self.api, self.admin, self.owner = shop.api, shop.admin, restaurant("Corner")
        self.asha = customer()
        with transaction() as session:
            dish = MenuItem(
                restaurant_id=uuid.UUID(self.owner["id"]), name="Biryani", price_minor=20000
            )
            session.add(dish)
            session.flush()
            self.dish = str(dish.id)

    def set_options(self, *groups: dict[str, Any], who: dict[str, Any] | None = None) -> Any:
        url = f"/api/restaurants/{self.owner['id']}/menu/{self.dish}/options"
        headers = bearer(who or self.owner)
        return self.api.client.put(url, json={"groups": list(groups)}, headers=headers)

    def body(self, *options: str, quantity: int = 1, **more: Any) -> dict[str, Any]:
        line = {"menu_item_id": self.dish, "quantity": quantity, "option_ids": list(options)}
        return {
            "restaurant_id": self.owner["id"],
            "items": [line],
            "delivery_address": DOOR,
        } | more

    def quote(self, *options: str, who: dict[str, Any] | None = None, **more: Any) -> Any:
        return self.api.client.post(
            "/api/orders/quote", json=self.body(*options, **more), headers=bearer(who or self.asha)
        )

    def order(self, *options: str, who: dict[str, Any] | None = None, **more: Any) -> Any:
        return self.api.order(who or self.asha, self.body(*options, **more))

    def coupon(self, code: str, kind: str = "FLAT", value: float = 50, **more: Any) -> Any:
        body = {"code": code, "kind": kind, "value": value} | more
        return self.api.client.post("/api/staff/coupons", json=body, headers=bearer(self.admin))

    def offered(self, who: dict[str, Any] | None = None) -> list[str]:
        found = self.api.get("/api/coupons", who or self.asha).json()["coupons"]
        return [c["code"] for c in found]


@pytest.fixture
def kitchen(shop: Shop) -> Kitchen:
    return Kitchen(shop)


def size(**more: Any) -> dict[str, Any]:
    options = [{"name": "Half"}, {"name": "Full", "price": 120}]
    return {"name": "Size", "min_choices": 1, "max_choices": 1, "options": options} | more


EXTRAS = {
    "name": "Extras",
    "max_choices": 2,
    "options": [
        {"name": "Raita", "price": 30},
        {"name": "Egg", "price": 15.5},
        {"name": "Salan", "price": 20, "is_available": False},
    ],
}


def test_the_bill_adds_up_and_is_what_gets_charged(kitchen: Kitchen) -> None:
    quote = kitchen.quote(quantity=2).json()
    assert quote == {
        "subtotal": 400,
        "delivery_fee": 25,
        "discount": 0,
        "tax": 24.5,
        "total": 449.5,
        "currency": "INR",
        "coupon_code": None,
        "coupon_problem": None,
    }
    order = kitchen.order(quantity=2, expected_total=449.5).json()
    assert {k: order[k] for k in ("subtotal", "delivery_fee", "discount", "tax", "total")} == {
        k: quote[k] for k in ("subtotal", "delivery_fee", "discount", "tax", "total")
    }
    short = kitchen.api.pay(order, amount=400)
    assert code(short) == "PAYMENT_AMOUNT_MISMATCH"
    assert kitchen.api.pay(order).json()["processed"] is True
    assert kitchen.quote(delivery_address=FAR_DOOR).json()["delivery_fee"] == 33
    listed = kitchen.api.client.get("/api/restaurants", params=NEAR).json()["restaurants"][0]
    assert listed["delivery_fee"] == 25


def test_nobody_is_charged_a_total_they_were_not_shown(kitchen: Kitchen) -> None:
    shown = kitchen.quote().json()["total"]
    url = f"/api/restaurants/{kitchen.owner['id']}/menu/{kitchen.dish}"
    kitchen.api.client.patch(url, json={"price": 210}, headers=bearer(kitchen.owner))
    refused = kitchen.order(expected_total=shown)
    assert (refused.status_code, code(refused)) == (409, "PRICE_CHANGED")
    now = refused.json()["error"]["details"]["total"]
    assert now == kitchen.quote().json()["total"] > shown
    assert kitchen.order(expected_total=now).status_code == 201


def test_evaluation_customers_pay_the_menu_price(shop: Shop) -> None:
    order = shop.order()
    assert order["total"] == order["subtotal"]
    assert (order["tax"], order["delivery_fee"], order["discount"]) == (0, 0, 0)


def test_sizes_and_add_ons_are_priced_and_kept(kitchen: Kitchen) -> None:
    groups = kitchen.set_options(size(), EXTRAS).json()["option_groups"]
    half, full = (o["id"] for o in groups[0]["options"])
    raita, egg, salan = (o["id"] for o in groups[1]["options"])
    placed = kitchen.order(full, egg, quantity=2)
    assert placed.status_code == 201, placed.text
    line = placed.json()["items"][0]
    assert (line["unit_price"], line["subtotal"]) == (335.5, 671)
    assert [(o["name"], o["price"]) for o in line["options"]] == [("Full", 120), ("Egg", 15.5)]
    for wrong in ([], [half, full], [half, half], [half, salan], [half, str(uuid.uuid4())]):
        assert code(kitchen.order(*wrong)) == "VALIDATION_ERROR", wrong
    assert kitchen.order(half, raita, egg).status_code == 201

    # An option keeps its ID through an edit, and orders keep what was bought.
    groups[0]["options"][1] |= {"name": "Large", "price": 150}
    after = kitchen.set_options(groups[0]).json()["option_groups"]
    assert [o["id"] for o in after[0]["options"]] == [half, full]
    kept = kitchen.api.get(f"/api/orders/{placed.json()['id']}", kitchen.asha).json()
    assert kept["items"][0] == line
    menu = kitchen.api.client.get(f"/api/restaurants/{kitchen.owner['id']}/menu").json()
    dish = next(i for i in menu["items"] if i["id"] == kitchen.dish)
    assert [g["name"] for g in dish["option_groups"]] == ["Size"]


def test_a_size_sets_the_price_and_add_ons_come_on_top(kitchen: Kitchen) -> None:
    plates = [
        {"name": "Single", "price": 120},
        {"name": "Double", "price": 240},
        {"name": "Mini", "price": 80, "is_available": False},
    ]
    saved = kitchen.set_options(size(options=plates, sets_price=True), EXTRAS).json()
    single, double = (o["id"] for o in saved["option_groups"][0]["options"][:2])
    egg = saved["option_groups"][1]["options"][1]["id"]
    assert saved["price"] == 120  # the cheapest on sale, not the 200 it had
    assert kitchen.quote(single).json()["subtotal"] == 120
    placed = kitchen.order(double, egg, quantity=2)
    line = placed.json()["items"][0]
    assert (line["unit_price"], line["subtotal"]) == (255.5, 511)
    assert code(kitchen.order(egg)) == "VALIDATION_ERROR"

    # The dish's own price cannot drift away from its sizes, and outlives them.
    url = f"/api/restaurants/{kitchen.owner['id']}/menu/{kitchen.dish}"
    edited = kitchen.api.client.patch(url, json={"price": 999}, headers=bearer(kitchen.owner))
    assert (edited.status_code, edited.json()["price"]) == (200, 120)
    assert kitchen.set_options(EXTRAS).json()["price"] == 120
    assert kitchen.quote().json()["subtotal"] == 120


def test_sizes_need_a_full_price_and_exactly_one_choice(kitchen: Kitchen) -> None:
    full = [{"name": "Half", "price": 90}, {"name": "Full", "price": 150}]
    good = size(options=full, sets_price=True)
    for groups in (
        [size(sets_price=True)],  # Half has no price
        [good | {"min_choices": 0}],
        [good | {"max_choices": 2}],
        [good, good | {"name": "Plate"}],
    ):
        assert kitchen.set_options(*groups).status_code == 422, groups


def test_options_that_cannot_work_are_refused(kitchen: Kitchen, shop: Shop) -> None:
    off = [{"name": "Half", "is_available": False}, {"name": "Full", "is_available": False}]
    for group in (
        size(max_choices=3),
        size(min_choices=2),
        size(options=[]),
        size(options=off),
        size(options=[{"name": "Half", "price": -1}, {"name": "Full"}]),
    ):
        assert kitchen.set_options(group).status_code == 422, group
    assert kitchen.set_options(size(), who=shop.restaurant).status_code == 403
    # Someone else's option ID, or one sent twice, becomes a new option.
    stranger = str(uuid.uuid4())
    options = [{"id": stranger, "name": "A"}, {"id": stranger, "name": "B"}]
    saved = kitchen.set_options(size(options=options)).json()["option_groups"][0]["options"]
    assert stranger not in {o["id"] for o in saved} and saved[0]["id"] != saved[1]["id"]


def test_a_repeated_order_ignores_the_order_of_choices(kitchen: Kitchen) -> None:
    options = kitchen.set_options(EXTRAS).json()["option_groups"][0]["options"]
    raita, egg = options[0]["id"], options[1]["id"]
    first = kitchen.api.order(kitchen.asha, kitchen.body(raita, egg), key="k")
    again = kitchen.api.order(kitchen.asha, kitchen.body(egg, raita), key="k")
    assert first.json()["id"] == again.json()["id"]
    assert code(kitchen.api.order(kitchen.asha, kitchen.body(raita), key="k")) == (
        "IDEMPOTENCY_CONFLICT"
    )


def test_a_coupon_from_creation_to_the_bill(kitchen: Kitchen) -> None:
    made = kitchen.coupon("save20", "PERCENT", 20, max_discount=30, min_order=150, max_uses=5)
    assert (made.status_code, made.json()["title"]) == (201, "20% off, up to ₹30")
    assert made.json()["condition"] == "On food worth ₹150 or more"
    assert code(kitchen.coupon("SAVE20")) == "COUPON_EXISTS"
    kitchen.coupon("SECRET", is_listed=False)
    kitchen.coupon("RIDEFREE", "FREE_DELIVERY", max_uses_per_customer=None)
    assert kitchen.offered() == ["RIDEFREE", "SAVE20"]

    quote = kitchen.quote(coupon_code="Save20").json()
    assert (quote["discount"], quote["tax"], quote["total"]) == (30, 13, 208)
    order = kitchen.order(coupon_code="SAVE20").json()
    assert (order["coupon_code"], order["total"]) == ("SAVE20", 208)
    assert kitchen.offered() == ["RIDEFREE"]
    assert code(kitchen.order(coupon_code="SAVE20")) == "COUPON_NOT_USABLE"
    refused = kitchen.quote(coupon_code="SAVE20").json()
    assert (refused["discount"], refused["coupon_code"]) == (0, None)
    assert refused["coupon_problem"] == "You've already used SAVE20"
    free = kitchen.quote(coupon_code="RIDEFREE").json()
    assert (free["discount"], free["total"]) == (25, 210)
    assert kitchen.quote(coupon_code="SECRET").json()["discount"] == 50

    # A cancelled order gives its use back.
    kitchen.api.status(kitchen.asha, order["id"], "CANCELLED")
    assert kitchen.order(coupon_code="SAVE20").status_code == 201
    row = next(
        c
        for c in kitchen.api.get("/api/staff/coupons", kitchen.admin).json()["coupons"]
        if c["code"] == "SAVE20"
    )
    assert (row["uses"], row["discounts"]) == (1, 30)


def test_when_a_coupon_does_not_apply(kitchen: Kitchen) -> None:
    now = datetime.now(UTC)
    ended = kitchen.coupon("ENDED", ends_at=(now - timedelta(hours=1)).isoformat())
    assert ended.status_code == 201
    kitchen.coupon("LATER", starts_at=(now + timedelta(hours=1)).isoformat())
    kitchen.coupon("BIG", min_order=250.5)
    stopped = kitchen.coupon("STOPPED").json()["id"]
    url = f"/api/staff/coupons/{stopped}"
    kitchen.api.client.patch(url, json={"is_active": False}, headers=bearer(kitchen.admin))
    kitchen.coupon("FIRST", first_order_only=True, max_uses_per_customer=None)

    def problem(code: str) -> str | None:
        found: str | None = kitchen.quote(coupon_code=code).json()["coupon_problem"]
        return found

    assert problem("ENDED") == "ENDED has ended"
    assert problem("STOPPED") == "STOPPED has ended"
    assert problem("LATER") == "LATER hasn't started yet"
    assert problem("BIG") == "Add ₹50.5 more of food to use BIG"
    assert problem("NOPE") == "That coupon code doesn't exist"
    assert problem("FIRST") is None
    assert kitchen.offered() == ["FIRST", "BIG"]
    assert kitchen.order().status_code == 201
    assert problem("FIRST") == "FIRST is only for your first order"
    actions = [
        e["action"] for e in kitchen.api.get("/api/staff/audit", kitchen.admin).json()["entries"]
    ]
    assert actions.count("coupon.create") == 5 and "coupon.stop" in actions


def test_coupon_codes_cannot_be_guessed(kitchen: Kitchen, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "rate_limit_enabled", True)
    monkeypatch.setattr(limits, "_paused_until", 0.0)
    monkeypatch.setattr(coupons, "WRONG_CODES_PER_MINUTE", 3)
    # Two windows' worth, so a minute that turns over halfway cannot hide the limit.
    codes = [kitchen.quote(coupon_code=f"GUESS{n}").status_code for n in range(8)]
    assert codes[:3] == [200] * 3 and 429 in codes


@pytest.mark.parametrize(
    "bad",
    [
        {"kind": "PERCENT", "value": 0},
        {"kind": "PERCENT", "value": 91},
        {"kind": "PERCENT", "value": 12.5},
        {"value": 0},
        {"max_discount": 10},
        {"code": "A B C"},
        {"starts_at": "2030-01-02T00:00:00Z", "ends_at": "2030-01-01T00:00:00Z"},
    ],
)
def test_impossible_coupons_are_refused(kitchen: Kitchen, bad: dict[str, Any]) -> None:
    body = {"code": "GOOD", "kind": "FLAT", "value": 50} | bad
    reply = kitchen.api.client.post("/api/staff/coupons", json=body, headers=bearer(kitchen.admin))
    assert reply.status_code == 422


def together(count: int, work: Callable[[int], Any]) -> list[int]:
    with ThreadPoolExecutor(count) as pool:
        return sorted(r.status_code for r in pool.map(work, range(count)))


def test_the_last_use_goes_to_one_customer(kitchen: Kitchen) -> None:
    kitchen.coupon("LAST2", max_uses=2)
    people = [customer() for _ in range(8)]
    codes = together(8, lambda n: kitchen.order(who=people[n], coupon_code="LAST2"))
    assert codes == [201] * 2 + [409] * 6


def test_one_customer_cannot_use_a_coupon_twice_at_once(kitchen: Kitchen) -> None:
    kitchen.coupon("ONCE")
    assert together(6, lambda _: kitchen.order(coupon_code="ONCE")) == [201] + [409] * 5


def test_two_first_order_coupons_at_once_give_one_discount(kitchen: Kitchen) -> None:
    for n in range(4):
        kitchen.coupon(f"FIRST{n}", first_order_only=True)
    codes = together(4, lambda n: kitchen.order(coupon_code=f"FIRST{n}"))
    assert codes == [201] + [409] * 3


def test_support_staff_can_look_at_coupons(api: Api, shop: Shop) -> None:
    nothing = {"coupons": [], "has_more": False}
    assert api.get("/api/staff/coupons", shop.admin).json() == nothing
    assert api.get("/api/staff/coupons", shop.customer).status_code == 403
