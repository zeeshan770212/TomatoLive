import hashlib
import hmac
import itertools
import json
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from httpx import Response
from pydantic import SecretStr
from sqlalchemy import func, select, update

from app.config import get_settings
from app.infrastructure.database import transaction
from app.main import create_app
from app.models import Order, OrderEvent, OutboxEvent, Payment
from app.modules.orders.timeouts import cancel_overdue
from app.modules.payments import razorpay
from app.modules.payments.gateway import check_unconfirmed
from app.modules.payments.refunds import refund, refund_due
from tests.helpers import bearer, code
from tests.integration.conftest import Shop
from tests.integration.test_accounts import Inbox, customer, staff

SECRET, HOOK = "key-secret", "hook-secret"


def digest(secret: str, message: bytes) -> str:
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


class Razorpay:
    """Plays Razorpay, with its rules: an order is paid once, a key means one refund, and no
    more goes back than came in."""

    def __init__(self) -> None:
        self.orders: dict[str, dict[str, Any]] = {}
        self.payments: dict[str, dict[str, Any]] = {}
        self.refunds: dict[str, dict[str, Any]] = {}
        self.keys: dict[str, str] = {}
        self.asked_with: set[str] = set()
        self.down = self.lose_reply = False
        self.refund_status = "processed"
        self.refuse: str | None = None
        self.numbers = itertools.count(1)
        self.meanwhile: Callable[[], object] | None = None

    def handle(self, request: httpx.Request) -> Response:
        if self.down:
            raise httpx.ConnectTimeout("down")
        assert request.headers["Authorization"].startswith("Basic ")
        assert (request.url.host, request.url.path[:4]) == ("api.razorpay.com", "/v1/")
        body = json.loads(request.content or b"{}")
        match request.method, *request.url.path.split("/")[2:]:
            case "POST", "orders":
                if meanwhile := self.meanwhile:
                    self.meanwhile = None
                    meanwhile()
                name = f"order_{next(self.numbers)}"
                self.orders[name] = body
                return Response(200, json={"id": name, "status": "created", **body})
            case "GET", "orders", order, "payments":
                items = [p for p in self.payments.values() if p["order_id"] == order]
                return Response(200, json={"items": items, "count": len(items)})
            case "GET", "payments", name:
                return Response(200, json=self.payments[name])
            case "POST", "payments", name, "capture":
                self.payments[name]["status"] = "captured"
                return Response(200, json=self.payments[name])
            case "GET", "refunds", name:
                return Response(200, json=self.refunds[name])
            case "POST", "payments", name, "refund":
                return self._refund(name, body, request.headers["X-Refund-Idempotency"])
        raise AssertionError(request.url)

    def _refund(self, name: str, body: dict[str, Any], key: str) -> Response:
        payment = self.payments[name]
        self.asked_with.add(key)
        if key not in self.keys:
            problem = self.refuse
            if payment["amount_refunded"] + body["amount"] > payment["amount"]:
                problem = "The payment has been fully refunded already"
            if problem:
                return Response(400, json={"error": {"description": problem}})
            made = f"rfnd_{next(self.numbers)}"
            self.keys[key] = made
            self.refunds[made] = {
                "id": made,
                "payment_id": name,
                "amount": body["amount"],
                "status": self.refund_status,
            }
            if self.refund_status != "failed":
                payment["amount_refunded"] += body["amount"]
        if self.lose_reply:
            raise httpx.ReadTimeout("lost")
        return Response(200, json=self.refunds[self.keys[key]])

    def take_money(self, order: str, status: str = "captured") -> str:
        name = f"pay_{next(self.numbers)}"
        asked = self.orders[order]
        self.payments[name] = {
            "id": name,
            "order_id": order,
            "amount": asked["amount"],
            "currency": asked["currency"],
            "status": status,
            "amount_refunded": 0,
        }
        return name


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> Iterator[Razorpay]:
    stand_in = Razorpay()
    settings = get_settings()
    monkeypatch.setattr(settings, "razorpay_key_id", "rzp_test_1")
    monkeypatch.setattr(settings, "razorpay_key_secret", SecretStr(SECRET))
    monkeypatch.setattr(settings, "razorpay_webhook_secret", SecretStr(HOOK))
    client = httpx.Client(transport=httpx.MockTransport(stand_in.handle))
    monkeypatch.setattr(razorpay, "get_client", lambda: client)
    yield stand_in


class Buyer:
    """A real customer, signed in, unlike the evaluation accounts of `shop`."""

    def __init__(self, shop: Shop, inbox: Inbox) -> None:
        self.shop = shop
        self.who = customer(shop.api, inbox)

    def order(self) -> str:
        reply = self.shop.api.order(self.who, {"restaurant_id": self.shop.restaurant["id"]})
        assert reply.status_code == 201, reply.text
        return str(reply.json()["id"])

    def post(self, path: str, body: Any, who: dict[str, Any] | None = None) -> Response:
        headers = bearer(who or self.who)
        reply: Response = self.shop.api.client.post(f"/api{path}", json=body, headers=headers)
        return reply

    def start(self, order_id: str) -> dict[str, Any]:
        reply = self.post("/payments/checkout", {"order_id": order_id})
        assert reply.status_code == 200, reply.text
        body: dict[str, Any] = reply.json()
        return body

    def confirm(self, order_id: str, payment: str, signature: str, **who: Any) -> Response:
        body = {
            "order_id": order_id,
            "razorpay_payment_id": payment,
            "razorpay_signature": signature,
        }
        return self.post("/payments/razorpay/confirm", body, **who)

    def paid(self, gateway: Razorpay) -> tuple[str, str]:
        """An order paid for, and Razorpay's payment."""
        order_id = self.order()
        theirs = self.start(order_id)["razorpay"]["order_id"]
        payment = gateway.take_money(theirs)
        signature = digest(SECRET, f"{theirs}|{payment}".encode())
        assert self.confirm(order_id, payment, signature).json()["paid"] is True
        return order_id, payment

    def cancel(self, order_id: str) -> None:
        assert self.shop.api.status(self.who, order_id, "CANCELLED").status_code == 200

    def view(self, order_id: str) -> tuple[str, str]:
        body = self.shop.api.get(f"/api/orders/{order_id}", self.who).json()
        return body["status"], body["payment_status"]


@pytest.fixture
def buyer(shop: Shop, inbox: Inbox, gateway: Razorpay) -> Buyer:
    return Buyer(shop, inbox)


def event(name: str, signature: str | None = None, **entities: Any) -> dict[str, Any]:
    payload = {kind: {"entity": entity} for kind, entity in entities.items()}
    body = json.dumps({"event": name, "payload": payload}).encode()
    headers = {"X-Razorpay-Signature": signature or digest(HOOK, body)}
    return {"content": body, "headers": headers}


def hook(shop: Shop, request: dict[str, Any]) -> Response:
    reply: Response = shop.api.client.post("/api/payments/razorpay/webhook", **request)
    return reply


def happened(event_type: str) -> int:
    with transaction() as session:
        query = select(func.count()).where(OrderEvent.event_type == event_type)
        return session.scalar(query) or 0


def the_payment() -> Payment:
    with transaction() as session:
        payment = session.scalars(select(Payment)).one()
        session.expunge(payment)
        return payment


def make_older(minutes: int) -> None:
    with transaction() as session:
        age = timedelta(minutes=minutes)
        session.execute(update(Order).values(created_at=Order.created_at - age))
        session.execute(
            update(Payment).values(
                created_at=Payment.created_at - age,
                checked_at=Payment.checked_at - age,
                refund_requested_at=Payment.refund_requested_at - age,
            )
        )


# --- Paying


def test_a_payment_from_start_to_finish(buyer: Buyer, gateway: Razorpay) -> None:
    order_id = buyer.order()
    started = buyer.start(order_id)
    assert started["paid"] is False
    window = started["razorpay"]
    order = buyer.shop.api.get(f"/api/orders/{order_id}", buyer.who).json()
    assert window["amount"] == round(order["total"] * 100)
    assert gateway.orders[window["order_id"]]["amount"] == window["amount"]
    assert (window["key_id"], window["currency"]) == ("rzp_test_1", "INR")
    assert 800 < window["seconds_left"] <= 900
    assert SECRET not in json.dumps(started)
    assert buyer.view(order_id) == ("PLACED", "PENDING")

    payment = gateway.take_money(window["order_id"])
    signature = digest(SECRET, f"{window['order_id']}|{payment}".encode())
    for _ in range(2):
        assert buyer.confirm(order_id, payment, signature).json()["paid"] is True
    assert buyer.view(order_id) == ("PLACED", "SUCCEEDED")
    assert happened("PAYMENT_SUCCEEDED") == 1
    assert the_payment().provider_payment_id == payment
    assert buyer.start(order_id) == {"paid": True, "razorpay": None}
    assert buyer.shop.api.status(buyer.shop.restaurant, order_id, "ACCEPTED").status_code == 200


def test_the_browser_is_not_believed(buyer: Buyer, gateway: Razorpay) -> None:
    order_id = buyer.order()
    assert buyer.confirm(order_id, "pay_1", "0" * 64).status_code == 400  # never started
    theirs = buyer.start(order_id)["razorpay"]["order_id"]
    for signature in ("0" * 64, digest("guess", f"{theirs}|pay_1".encode())):
        reply = buyer.confirm(order_id, "pay_1", signature)
        assert (reply.status_code, code(reply)) == (400, "INVALID_PAYMENT_SIGNATURE")
    # A payment for another, cheaper order does not pay for this one.
    other = buyer.order()
    cheap = buyer.start(other)["razorpay"]["order_id"]
    payment = gateway.take_money(cheap)
    signature = digest(SECRET, f"{cheap}|{payment}".encode())
    assert buyer.confirm(order_id, payment, signature).status_code == 400
    assert buyer.view(order_id) == ("PLACED", "PENDING")
    # Signed correctly, but Razorpay itself knows of no payment.
    signature = digest(SECRET, f"{theirs}|pay_9".encode())
    assert buyer.confirm(order_id, "pay_9", signature).json()["paid"] is False
    assert buyer.view(order_id) == ("PLACED", "PENDING")
    stranger = buyer.shop.other_customer
    assert buyer.confirm(order_id, "pay_9", signature, who=stranger).status_code == 403


def test_two_tabs_share_one_razorpay_order(buyer: Buyer, gateway: Razorpay) -> None:
    order_id = buyer.order()
    others: list[dict[str, Any]] = []
    gateway.meanwhile = lambda: others.append(buyer.start(order_id))
    first = buyer.start(order_id)
    assert len(gateway.orders) == 2
    assert first["razorpay"]["order_id"] == others[0]["razorpay"]["order_id"]


def test_nobody_is_asked_to_pay_twice(buyer: Buyer, gateway: Razorpay) -> None:
    order_id = buyer.order()
    gateway.take_money(buyer.start(order_id)["razorpay"]["order_id"])
    assert buyer.start(order_id)["paid"] is True  # the browser never came back
    assert buyer.view(order_id) == ("PLACED", "SUCCEEDED")


def test_an_approved_payment_is_captured(buyer: Buyer, gateway: Razorpay) -> None:
    order_id = buyer.order()
    payment = gateway.take_money(buyer.start(order_id)["razorpay"]["order_id"], "authorized")
    assert buyer.start(order_id)["paid"] is True
    assert gateway.payments[payment]["status"] == "captured"


def test_failed_attempts_do_not_pay(buyer: Buyer, gateway: Razorpay) -> None:
    order_id = buyer.order()
    gateway.take_money(buyer.start(order_id)["razorpay"]["order_id"], "failed")
    assert buyer.start(order_id)["paid"] is False
    assert buyer.view(order_id) == ("PLACED", "PENDING")


def test_a_wrong_amount_does_not_pay(buyer: Buyer, gateway: Razorpay) -> None:
    order_id = buyer.order()
    payment = gateway.take_money(buyer.start(order_id)["razorpay"]["order_id"])
    for change in ({"amount": 100}, {"currency": "USD"}):
        request = event("payment.captured", payment=gateway.payments[payment] | change)
        assert hook(buyer.shop, request).json()["processed"] is False
    assert buyer.view(order_id) == ("PLACED", "PENDING")


def test_razorpay_being_down_is_explained(buyer: Buyer, gateway: Razorpay) -> None:
    order_id = buyer.order()
    gateway.down = True
    reply = buyer.post("/payments/checkout", {"order_id": order_id})
    assert (reply.status_code, code(reply)) == (503, "PAYMENTS_UNAVAILABLE")
    gateway.down = False
    theirs = buyer.start(order_id)["razorpay"]["order_id"]
    payment = gateway.take_money(theirs)
    gateway.down = True
    signature = digest(SECRET, f"{theirs}|{payment}".encode())
    assert buyer.confirm(order_id, payment, signature).json()["paid"] is False
    gateway.down = False
    make_older(2)
    assert check_unconfirmed() == 1
    assert buyer.view(order_id) == ("PLACED", "SUCCEEDED")


def test_the_worker_finds_payments_nobody_reported(buyer: Buyer, gateway: Razorpay) -> None:
    order_id = buyer.order()
    theirs = buyer.start(order_id)["razorpay"]["order_id"]
    make_older(2)
    assert check_unconfirmed() == 0
    gateway.take_money(theirs)
    assert check_unconfirmed() == 0  # asked a moment ago
    make_older(3)
    assert check_unconfirmed() == 1
    assert buyer.view(order_id) == ("PLACED", "SUCCEEDED")
    make_older(60)
    assert check_unconfirmed() == 0


def test_evaluation_accounts_and_tiny_bills_do_not_use_razorpay(
    shop: Shop, gateway: Razorpay
) -> None:
    order = shop.order()
    assert shop.api.pay(order).json()["processed"] is True
    order = shop.order()
    reply = shop.api.client.post(
        "/api/payments/checkout", json={"order_id": order["id"]}, headers=bearer(shop.customer)
    )
    assert reply.json() == {"paid": True, "razorpay": None}
    assert gateway.orders == {}


def test_the_public_test_secret_cannot_pay_a_real_order(buyer: Buyer) -> None:
    order_id = buyer.order()
    order = buyer.shop.api.get(f"/api/orders/{order_id}", buyer.who).json()
    assert buyer.shop.api.pay(order).json()["processed"] is False
    assert buyer.view(order_id) == ("PLACED", "PENDING")


def test_orders_from_before_the_keys_were_set_are_not_free(
    shop: Shop, inbox: Inbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    buyer = Buyer(shop, inbox)
    order_id = buyer.order()
    stand_in = Razorpay()
    client = httpx.Client(transport=httpx.MockTransport(stand_in.handle))
    monkeypatch.setattr(razorpay, "get_client", lambda: client)
    monkeypatch.setattr(get_settings(), "razorpay_key_id", "rzp_test_1")
    monkeypatch.setattr(get_settings(), "razorpay_key_secret", SecretStr(SECRET))
    assert buyer.start(order_id)["paid"] is False
    assert the_payment().provider == "razorpay"


def test_production_sells_through_razorpay(
    gateway: Razorpay, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "app_env", "production")
    with TestClient(create_app()) as client:
        assert "/api/payments/checkout" in client.get("/openapi.json").json()["paths"]
        policy = client.get("/health/live").headers["Content-Security-Policy"]
    assert "script-src 'self' https://checkout.razorpay.com" in policy


def test_pages_allow_razorpay_only_when_it_is_used(shop: Shop) -> None:
    policy = shop.api.client.get("/health/live").headers["Content-Security-Policy"]
    assert "razorpay" not in policy


# --- Razorpay's events


def test_an_event_pays_once(buyer: Buyer, gateway: Razorpay) -> None:
    order_id = buyer.order()
    payment = gateway.take_money(buyer.start(order_id)["razorpay"]["order_id"])
    request = event("payment.captured", payment=gateway.payments[payment])
    expected = [(True, False), (False, True)]
    for processed, duplicate in expected:
        reply = hook(buyer.shop, request)
        assert reply.status_code == 200
        assert (reply.json()["processed"], reply.json()["duplicate"]) == (processed, duplicate)
    # The same payment under another event name.
    again = event("order.paid", payment=gateway.payments[payment])
    assert hook(buyer.shop, again).json()["processed"] is False
    assert buyer.view(order_id) == ("PLACED", "SUCCEEDED")
    assert happened("PAYMENT_SUCCEEDED") == 1
    # A second customer's event is a different one.
    other = buyer.order()
    payment = gateway.take_money(buyer.start(other)["razorpay"]["order_id"])
    request = event("payment.captured", payment=gateway.payments[payment])
    assert hook(buyer.shop, request).json()["processed"] is True


def test_forged_events_are_refused(
    buyer: Buyer, gateway: Razorpay, monkeypatch: pytest.MonkeyPatch
) -> None:
    order_id = buyer.order()
    payment = gateway.take_money(buyer.start(order_id)["razorpay"]["order_id"])
    entity = gateway.payments[payment]
    for signature in ("0" * 64, "é", "whsec_aiopen_r2_test"):
        request = event("payment.captured", payment=entity)
        request["headers"] = {"X-Razorpay-Signature": signature.encode()}
        reply = hook(buyer.shop, request)
        assert (reply.status_code, code(reply)) == (401, "INVALID_WEBHOOK_SIGNATURE")
    missing = event("payment.captured", payment=entity) | {"headers": {}}
    assert hook(buyer.shop, missing).status_code == 401
    monkeypatch.setattr(get_settings(), "razorpay_webhook_secret", None)
    unset = event("payment.captured", payment=entity)
    unset["headers"] = {"X-Razorpay-Signature": digest("", unset["content"])}
    assert hook(buyer.shop, unset).status_code == 401
    assert buyer.view(order_id) == ("PLACED", "PENDING")


def test_events_about_other_things_are_acknowledged(buyer: Buyer) -> None:
    stranger = {"id": "pay_x", "order_id": "order_x", "amount": 1, "currency": "INR"}
    for request in (
        event("payment.captured", payment=stranger | {"status": "captured"}),
        event("payment.captured", payment={"id": 1}),
        event("payment.failed", payment={}),
        event("refund.processed", refund={"id": "r", "payment_id": "x"}),
        event("refund.processed", refund=stranger | {"payment_id": "x", "status": "processed"}),
        {"content": b"[]", "headers": {"X-Razorpay-Signature": digest(HOOK, b"[]")}},
    ):
        reply = hook(buyer.shop, request)
        assert (reply.status_code, reply.json()["processed"]) == (200, False)


# --- Giving it back


def test_cancelling_returns_the_money(buyer: Buyer, gateway: Razorpay) -> None:
    order_id, payment = buyer.paid(gateway)
    buyer.cancel(order_id)
    assert buyer.view(order_id) == ("CANCELLED", "SUCCEEDED")  # not said before it is true
    for _ in range(2):
        assert refund(uuid.UUID(order_id)) is True
    assert buyer.view(order_id) == ("CANCELLED", "REFUNDED")
    assert len(gateway.refunds) == 1
    assert gateway.payments[payment]["amount_refunded"] == gateway.payments[payment]["amount"]
    assert happened("PAYMENT_REFUNDED") == 1


def test_an_order_that_goes_ahead_is_not_refunded(buyer: Buyer, gateway: Razorpay) -> None:
    order_id, _ = buyer.paid(gateway)
    refund(uuid.UUID(order_id))
    refund_due()
    assert gateway.refunds == {}
    assert buyer.view(order_id) == ("PLACED", "SUCCEEDED")


def test_a_lost_reply_does_not_refund_twice(buyer: Buyer, gateway: Razorpay) -> None:
    order_id, payment = buyer.paid(gateway)
    buyer.cancel(order_id)
    gateway.lose_reply = True
    assert refund(uuid.UUID(order_id)) is False
    assert buyer.view(order_id) == ("CANCELLED", "SUCCEEDED")
    gateway.lose_reply = False
    refund_due()  # too soon
    assert buyer.view(order_id) == ("CANCELLED", "SUCCEEDED")
    make_older(2)
    refund_due()
    assert buyer.view(order_id) == ("CANCELLED", "REFUNDED")
    assert len(gateway.refunds) == len(gateway.asked_with) == 1


def test_simultaneous_refunds_are_one(buyer: Buyer, gateway: Razorpay) -> None:
    order_id, _ = buyer.paid(gateway)
    buyer.cancel(order_id)
    with ThreadPoolExecutor(4) as pool:
        assert all(pool.map(refund, [uuid.UUID(order_id)] * 4))
    assert len(gateway.refunds) == 1
    assert happened("PAYMENT_REFUNDED") == 1


@pytest.mark.parametrize("by_event", [True, False])
def test_a_slow_refund_is_followed_up(buyer: Buyer, gateway: Razorpay, by_event: bool) -> None:
    order_id, _ = buyer.paid(gateway)
    buyer.cancel(order_id)
    gateway.refund_status = "pending"
    refund(uuid.UUID(order_id))
    assert buyer.view(order_id) == ("CANCELLED", "SUCCEEDED")
    (slow,) = gateway.refunds.values()
    slow["status"] = "processed"
    if by_event:
        assert hook(buyer.shop, event("refund.processed", refund=slow)).json()["processed"] is True
    else:
        make_older(2)
        refund_due()
    assert buyer.view(order_id) == ("CANCELLED", "REFUNDED")
    assert len(gateway.refunds) == 1


def test_money_that_arrives_after_cancelling_goes_back(buyer: Buyer, gateway: Razorpay) -> None:
    order_id = buyer.order()
    theirs = buyer.start(order_id)["razorpay"]["order_id"]
    make_older(16)
    assert cancel_overdue() == 1
    reply = buyer.post("/payments/checkout", {"order_id": order_id})
    assert code(reply) == "ORDER_CANCELLED"
    waiting = gateway.take_money(theirs, "authorized")
    assert check_unconfirmed() == 0
    assert gateway.payments[waiting]["status"] == "authorized"  # Razorpay returns it itself
    gateway.payments[waiting]["status"] = "captured"
    make_older(10)
    assert check_unconfirmed() == 1
    assert buyer.view(order_id) == ("CANCELLED", "SUCCEEDED")
    refund_due()
    assert buyer.view(order_id) == ("CANCELLED", "REFUNDED")


def test_staff_see_and_retry_a_refused_refund(buyer: Buyer, gateway: Razorpay) -> None:
    api = buyer.shop.api
    order_id, _ = buyer.paid(gateway)
    buyer.cancel(order_id)
    gateway.refuse = "Your account does not have enough balance"
    refund(uuid.UUID(order_id))
    make_older(600)
    refund_due()  # a refusal waits for a person
    (row,) = api.get("/api/operations/refunds", staff("SUPPORT")).json()["refunds"]
    assert (row["status"], row["problem"], row["order_id"]) == ("FAILED", gateway.refuse, order_id)
    assert buyer.view(order_id) == ("CANCELLED", "SUCCEEDED")

    boss = staff("OPERATIONS")
    url = f"/operations/refunds/{row['id']}/retry"
    gateway.refuse = None
    reply = buyer.post(url, {}, boss)
    assert (reply.status_code, reply.json()["status"]) == (200, "PENDING")
    assert reply.json()["problem"] is None
    assert code(buyer.post(url, {}, boss)) == "REFUND_NOT_FAILED"
    refund(uuid.UUID(order_id))
    assert buyer.view(order_id) == ("CANCELLED", "REFUNDED")
    assert code(buyer.post(f"/operations/refunds/{uuid.uuid4()}/retry", {}, boss)) == (
        "REFUND_NOT_FOUND"
    )
    assert buyer.shop.api.get("/api/staff/audit", buyer.shop.admin).json()["entries"]


def test_a_refund_that_fails_later_is_shown_and_can_be_repeated(
    buyer: Buyer, gateway: Razorpay
) -> None:
    order_id, _ = buyer.paid(gateway)
    buyer.cancel(order_id)
    gateway.refund_status = "failed"
    refund(uuid.UUID(order_id))
    first = the_payment()
    assert first.refund_status == "FAILED"
    gateway.refund_status = "pending"
    buyer.post(f"/operations/refunds/{first.id}/retry", {}, staff("OPERATIONS"))
    refund(uuid.UUID(order_id))
    assert len(gateway.refunds) == 2  # a new key, or Razorpay would repeat the failure
    old = gateway.refunds[first.refund_id or ""]
    assert hook(buyer.shop, event("refund.failed", refund=old)).json()["processed"] is False
    assert the_payment().refund_status == "PENDING"


def test_a_refund_made_on_razorpays_dashboard_is_noticed(buyer: Buyer, gateway: Razorpay) -> None:
    order_id, payment = buyer.paid(gateway)
    gateway.payments[payment]["amount_refunded"] = gateway.payments[payment]["amount"]
    buyer.cancel(order_id)
    refund(uuid.UUID(order_id))
    assert buyer.view(order_id) == ("CANCELLED", "REFUNDED")
    assert gateway.refunds == {}


def test_a_partial_refund_is_not_a_refund(buyer: Buyer, gateway: Razorpay) -> None:
    order_id, payment = buyer.paid(gateway)
    part = {"id": "rfnd_p", "payment_id": payment, "amount": 100, "status": "processed"}
    assert hook(buyer.shop, event("refund.processed", refund=part)).json()["processed"] is False
    assert buyer.view(order_id) == ("PLACED", "SUCCEEDED")


def test_mock_payments_are_returned_too(shop: Shop) -> None:
    order_id = shop.order_at("ACCEPTED")["id"]
    shop.api.status(shop.restaurant, order_id, "CANCELLED")
    refund_due()
    body = shop.api.get(f"/api/orders/{order_id}", shop.customer).json()
    assert (body["status"], body["payment_status"]) == ("CANCELLED", "REFUNDED")
    with transaction() as session:
        wanted = OutboxEvent.event_type == "REFUND_REQUIRED"
        assert session.scalar(select(func.count()).where(wanted)) == 1
