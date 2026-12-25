import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from sqlalchemy import func, select

from app.infrastructure.database import transaction
from app.models import OrderEvent, OutboxEvent, Payment, WebhookEvent
from tests.helpers import code, signature
from tests.integration.conftest import Shop


def outbox(event_type: str) -> int:
    with transaction() as session:
        query = select(func.count()).where(OutboxEvent.event_type == event_type)
        return session.scalar(query) or 0


def event(order: dict[str, Any], event_id: str = "evt_1", **changes: Any) -> bytes:
    content = {
        "id": event_id,
        "type": "payment.succeeded",
        "data": {"order_id": order["id"], "amount": order["total"]},
    }
    return json.dumps(content | changes).encode()


def view(shop: Shop, order: dict[str, Any]) -> tuple[str, str]:
    body = shop.api.get(f"/api/orders/{order['id']}", shop.customer).json()
    return body["status"], body["payment_status"]


def test_payment_marks_the_order_paid_but_not_accepted(shop: Shop) -> None:
    order = shop.order()
    response = shop.api.pay(order)
    assert response.status_code == 200
    assert response.json() == {"received": True, "processed": True, "duplicate": False}
    assert view(shop, order) == ("PLACED", "SUCCEEDED")
    assert outbox("PAYMENT_SUCCEEDED") == 1
    with transaction() as session:
        payment = session.scalars(select(Payment)).one()
        assert payment.status == "SUCCEEDED" and payment.succeeded_at is not None


def test_signature_covers_raw_bytes(shop: Shop) -> None:
    order_id = shop.order()["id"].encode()
    body = b'{ "type" : "payment.succeeded",\n  "id":"evt_raw", '
    body += b'"data": {"amount": 250.00, "order_id": "%s"}}' % order_id
    assert shop.api.webhook(body).json()["processed"] is True


def test_forged_and_stale_events_are_rejected(shop: Shop) -> None:
    order = shop.order()
    body = event(order)
    now = int(time.time())
    for header, expected in [
        ("", "INVALID_WEBHOOK_SIGNATURE"),
        (signature(body, secret="guess"), "INVALID_WEBHOOK_SIGNATURE"),
        (signature(event(order, "evt_2")), "INVALID_WEBHOOK_SIGNATURE"),
        (signature(body, now - 3600), "WEBHOOK_TIMESTAMP_INVALID"),
        (signature(body, now + 3600), "WEBHOOK_TIMESTAMP_INVALID"),
    ]:
        response = shop.api.webhook(body, header)
        assert (response.status_code, code(response)) == (401, expected)
    assert view(shop, order) == ("PLACED", "PENDING")
    # Authentication comes first: unsigned senders learn nothing about their payload.
    assert shop.api.webhook(b"not json", "t=1,v1=" + "0" * 64).status_code == 401


def test_redelivery_is_acknowledged_once(shop: Shop) -> None:
    order = shop.order()
    body = event(order)
    assert shop.api.webhook(body).json()["processed"] is True
    # A provider signs each retry again, with a new timestamp.
    retry = shop.api.webhook(body, signature(body, int(time.time()) - 5))
    assert retry.status_code == 200
    assert retry.json() == {"received": True, "processed": False, "duplicate": True}
    assert outbox("PAYMENT_SUCCEEDED") == 1


def test_event_id_reuse_with_other_content_conflicts(shop: Shop) -> None:
    first, second = shop.order(), shop.order()
    shop.api.webhook(event(first))
    response = shop.api.webhook(event(second))
    assert (response.status_code, code(response)) == (409, "WEBHOOK_EVENT_CONFLICT")
    assert view(shop, second) == ("PLACED", "PENDING")


def test_second_event_for_a_paid_order_is_ignored(shop: Shop) -> None:
    order = shop.order()
    shop.api.pay(order, "evt_1")
    response = shop.api.pay(order, "evt_2")
    assert response.json() == {"received": True, "processed": False, "duplicate": False}
    assert outbox("PAYMENT_SUCCEEDED") == 1
    with transaction() as session:
        assert session.get_one(WebhookEvent, "evt_2").processing_status == "IGNORED"


@pytest.mark.parametrize("same_id", [True, False])
def test_concurrent_deliveries_pay_once(shop: Shop, same_id: bool) -> None:
    order = shop.order()
    bodies = [event(order, "evt" if same_id else f"evt_{n}") for n in range(12)]
    with ThreadPoolExecutor(12) as pool:
        responses = list(pool.map(shop.api.webhook, bodies))
    assert {r.status_code for r in responses} == {200}
    assert sum(r.json()["processed"] for r in responses) == 1
    assert sum(r.json()["duplicate"] for r in responses) == (11 if same_id else 0)
    assert outbox("PAYMENT_SUCCEEDED") == 1
    with transaction() as session:
        query = select(func.count()).where(OrderEvent.event_type == "PAYMENT_SUCCEEDED")
        assert session.scalar(query) == 1


def test_wrong_amount_is_rejected_and_can_be_corrected(shop: Shop) -> None:
    order = shop.order()
    for amount in (order["total"] + 1, order["total"] * 100, 0):
        response = shop.api.pay(order, "evt_1", amount=amount)
        assert (response.status_code, code(response)) == (422, "PAYMENT_AMOUNT_MISMATCH")
    assert view(shop, order) == ("PLACED", "PENDING")
    assert shop.api.pay(order, "evt_1").json()["processed"] is True


def test_invalid_events_are_rejected(shop: Shop) -> None:
    order = shop.order()
    for body in (
        b"not json",
        event(order, type="payment.failed"),
        event(order, id=""),
        event(order, data={"order_id": order["id"]}),
        event(order, data={"order_id": "nope", "amount": 1}),
    ):
        response = shop.api.webhook(body)
        assert (response.status_code, code(response)) == (422, "VALIDATION_ERROR")
    unknown = shop.api.webhook(event({"id": str(uuid.uuid4()), "total": 1}))
    assert (unknown.status_code, code(unknown)) == (404, "ORDER_NOT_FOUND")
    huge = shop.api.webhook(b" " * 70_000)
    assert (huge.status_code, code(huge)) == (413, "PAYLOAD_TOO_LARGE")


def test_payment_after_cancellation_needs_a_refund(shop: Shop) -> None:
    order = shop.order()
    shop.api.status(shop.customer, order["id"], "CANCELLED")
    assert shop.api.pay(order).json()["processed"] is True
    assert view(shop, order) == ("CANCELLED", "SUCCEEDED")
    assert outbox("REFUND_REQUIRED") == 1
    assert shop.api.status(shop.restaurant, order["id"], "ACCEPTED").status_code == 409


def test_payment_racing_cancellation_always_ends_in_one_refund(shop: Shop) -> None:
    for expected in range(1, 6):
        order = shop.order()
        with ThreadPoolExecutor(2) as pool:
            pool.submit(shop.api.pay, order)
            pool.submit(shop.api.status, shop.customer, order["id"], "CANCELLED")
        assert view(shop, order) == ("CANCELLED", "SUCCEEDED")
        assert outbox("REFUND_REQUIRED") == expected
