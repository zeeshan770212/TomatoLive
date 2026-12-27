import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from sqlalchemy import func, select, update

from app.config import get_settings
from app.infrastructure.database import transaction
from app.models import (
    IdempotencyKey,
    MenuItem,
    Order,
    OrderEvent,
    OrderItem,
    OutboxEvent,
    Payment,
    Restaurant,
)
from tests.helpers import bearer, code
from tests.integration.conftest import Shop

ADDRESS = {"address": "12 Example Road", "lat": 17.39, "lng": 78.49}


def count(model: Any) -> int:
    with transaction() as session:
        return session.scalar(select(func.count()).select_from(model)) or 0


def menu(shop: Shop, restaurant: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    restaurant = restaurant or shop.restaurant
    response = shop.api.get(f"/api/restaurants/{restaurant['id']}/menu", shop.customer)
    assert response.status_code == 200
    items: list[dict[str, Any]] = response.json()["items"]
    return items


def full_body(shop: Shop, **overrides: Any) -> dict[str, Any]:
    items = [{"menu_item_id": menu(shop)[1]["id"], "quantity": 2}]
    return {
        "restaurant_id": shop.restaurant["id"],
        "items": items,
        "delivery_address": ADDRESS,
        **overrides,
    }


def test_order_is_priced_from_the_menu(shop: Shop) -> None:
    body = full_body(shop, total=1, payment_status="SUCCEEDED", status="READY")
    body["items"][0]["price"] = 1
    body["items"].append({"menu_item_id": menu(shop)[0]["id"], "quantity": 1})
    response = shop.api.order(shop.customer, body)
    assert response.status_code == 201
    order = response.json()
    assert (order["status"], order["payment_status"]) == ("PLACED", "PENDING")
    assert order["total"] == 2 * 320 + 250
    assert order["delivery_address"] == ADDRESS
    assert order["created_at"].endswith("Z")
    assert shop.api.get(f"/api/orders/{order['id']}", shop.customer).json() == order

    with transaction() as session:
        payment = session.scalars(select(Payment)).one()
        assert (payment.status, payment.amount_minor) == ("PENDING", 89000)
        assert session.scalars(select(OrderEvent.event_type)).all() == ["ORDER_CREATED"]
        assert session.scalars(select(OutboxEvent.event_type)).all() == ["ORDER_CREATED"]


def test_price_changes_do_not_affect_existing_orders(shop: Shop) -> None:
    order = shop.order()
    with transaction() as session:
        session.execute(update(MenuItem).values(price_minor=1, name="Renamed"))
    again = shop.api.get(f"/api/orders/{order['id']}", shop.customer).json()
    assert again == order


def test_retry_returns_the_original_response(shop: Shop) -> None:
    body = full_body(shop)
    first = shop.api.order(shop.customer, body, "key-1")
    with transaction() as session:  # the retry must not be re-validated or re-priced
        session.execute(update(MenuItem).values(is_available=False))
    retry = shop.api.order(shop.customer, body, "key-1")
    assert (retry.status_code, retry.json()) == (201, first.json())
    assert count(Order) == count(Payment) == count(OutboxEvent) == 1


def test_key_reuse_for_another_request_conflicts(shop: Shop) -> None:
    body = full_body(shop)
    shop.api.order(shop.customer, body, "key-1")
    response = shop.api.order(shop.customer, body | {"customer_note": "Ring twice"}, "key-1")
    assert (response.status_code, code(response)) == (409, "IDEMPOTENCY_CONFLICT")
    assert count(Order) == 1


def test_keys_are_scoped_to_the_customer(shop: Shop) -> None:
    body = full_body(shop)
    first = shop.api.order(shop.customer, body, "key-1").json()
    second = shop.api.order(shop.other_customer, body, "key-1").json()
    assert first["id"] != second["id"]


def test_concurrent_retries_create_one_order(shop: Shop) -> None:
    body = full_body(shop)
    with ThreadPoolExecutor(12) as pool:
        responses = list(pool.map(lambda _: shop.api.order(shop.customer, body, "same"), range(24)))
    assert {r.status_code for r in responses} == {201}
    assert len({r.json()["id"] for r in responses}) == 1
    assert [count(m) for m in (Order, OrderItem, Payment, IdempotencyKey)] == [1, 1, 1, 1]


def test_failed_order_does_not_use_up_the_key(shop: Shop) -> None:
    bad = full_body(shop, items=[{"menu_item_id": str(uuid.uuid4()), "quantity": 1}])
    assert shop.api.order(shop.customer, bad, "key-1").status_code == 422
    assert count(IdempotencyKey) == 0
    assert shop.api.order(shop.customer, full_body(shop), "key-1").status_code == 201


def test_idempotency_key_is_required_and_bounded(shop: Shop) -> None:
    body = full_body(shop)
    for headers in ({}, {"Idempotency-Key": ""}, {"Idempotency-Key": "  "}):
        response = shop.api.client.post(
            "/api/orders", json=body, headers=bearer(shop.customer) | headers
        )
        assert (response.status_code, code(response)) == (400, "IDEMPOTENCY_KEY_REQUIRED")
    assert shop.api.order(shop.customer, body, "k" * 128).status_code == 201
    for key in ("k" * 129, "has space"):
        assert shop.api.order(shop.customer, body, key).status_code == 422


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"items": []}, "items"),
        ({"items": [{"menu_item_id": str(uuid.uuid4()), "quantity": 1}]}, "items.0.menu_item_id"),
        ({"items": [{"quantity": 0}]}, "items.0.quantity"),
        ({"items": [{"quantity": 21}]}, "items.0.quantity"),
        ({"items": [{"quantity": "2"}]}, "items.0.quantity"),
        ({"items": [{"quantity": 1}] * 51}, "items"),
        ({"restaurant_id": str(uuid.uuid4())}, "restaurant_id"),
        ({"restaurant_id": None}, "restaurant_id"),
        ({"delivery_address": ADDRESS | {"lat": 91}}, "delivery_address.lat"),
        ({"delivery_address": ADDRESS | {"lng": "78"}}, "delivery_address.lng"),
        ({"customer_note": "x" * 501}, "customer_note"),
        ({"customer_note": "nul\x00"}, "customer_note"),
    ],
)
def test_invalid_orders_name_the_field(shop: Shop, change: dict[str, Any], field: str) -> None:
    response = shop.api.order(shop.customer, full_body(shop) | change)
    assert (response.status_code, code(response)) == (422, "VALIDATION_ERROR")
    assert response.json()["error"]["details"]["fields"][0]["field"] == field
    assert count(Order) == 0


def test_unavailable_choices_are_rejected(shop: Shop) -> None:
    foreign = menu(shop, shop.other_restaurant)[0]["id"]
    line = {"menu_item_id": foreign, "quantity": 1}
    assert shop.api.order(shop.customer, full_body(shop, items=[line])).status_code == 422

    body = full_body(shop)
    with transaction() as session:
        session.execute(update(Restaurant).values(is_active=False))
    assert shop.api.order(shop.customer, body).status_code == 422
    path = f"/api/restaurants/{shop.restaurant['id']}/menu"
    assert shop.api.get(path, shop.customer).status_code == 404


def test_simplified_bodies_work_only_on_evaluation_deployments(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    restaurant_id = shop.restaurant["id"]
    default = menu(shop)[0]["price"]
    bodies: list[tuple[dict[str, Any], float]] = [
        ({}, default),
        ({"items": [{"name": "Pizza", "quantity": 3, "price": 9}]}, 3 * default),
        ({"delivery_address": {"lat": 17.4, "lng": 78.5}}, default),
        ({"items": [{"name": "Pizza", "qty": 2}]}, 2 * default),
        ({"delivery_address": "12 MG Road"}, default),
        ({"delivery_address": {"address": "12 MG Road"}}, default),
    ]
    for extra, total in bodies:
        response = shop.api.order(shop.customer, {"restaurant_id": restaurant_id} | extra)
        assert (response.status_code, response.json()["total"]) == (201, total)
    with transaction() as session:
        texts = session.scalars(select(Order.delivery_address_text)).all()
    assert texts.count("12 MG Road") == 2

    monkeypatch.setattr(get_settings(), "enable_eval_endpoints", False)
    response = shop.api.order(shop.customer, {"restaurant_id": restaurant_id})
    fields = {f["field"] for f in response.json()["error"]["details"]["fields"]}
    assert (response.status_code, fields) == (422, {"items", "delivery_address"})
    vague = full_body(shop, delivery_address="12 MG Road")
    assert shop.api.order(shop.customer, vague).status_code == 422
    assert shop.api.order(shop.customer, full_body(shop)).status_code == 201


def test_unknown_order(shop: Shop) -> None:
    response = shop.api.get(f"/api/orders/{uuid.uuid4()}", shop.customer)
    assert (response.status_code, code(response)) == (404, "ORDER_NOT_FOUND")
    assert shop.api.get("/api/orders/not-a-uuid", shop.customer).status_code == 422
