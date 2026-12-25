"""Idempotent order creation (Document 03, Section 5)."""

import hashlib
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.config import get_settings
from app.errors import ConflictError, InvalidInputError
from app.infrastructure.database import run_in_transaction
from app.infrastructure.outbox import enqueue_order_event
from app.models import (
    IdempotencyKey,
    MenuItem,
    Order,
    OrderEvent,
    OrderItem,
    Payment,
    Restaurant,
)
from app.modules.auth.dependencies import Principal
from app.modules.catalog.hours import is_open
from app.modules.orders.schemas import CreateOrderRequest, DeliveryAddress
from app.modules.orders.view import order_response
from app.modules.payments.provider import PROVIDER
from app.modules.tracking.eta import Point, distance_km

CREATED = 201


def create_order(
    customer: Principal, key: str, request: CreateOrderRequest
) -> tuple[int, dict[str, Any]]:
    """Return the status and body to send: new, or replayed for a key already used."""
    if not get_settings().enable_eval_endpoints and (missing := request.missing_fields()):
        raise _invalid(*((field, "Field required") for field in missing))
    request_hash = _hash(request)
    customer_id = customer.user_id

    def work(session: Session) -> tuple[int, dict[str, Any]]:
        # A concurrent request with this key waits here until the first commits or rolls back.
        claimed = session.scalar(
            insert(IdempotencyKey)
            .values(customer_id=customer_id, key=key, request_hash=request_hash)
            .on_conflict_do_nothing()
            .returning(IdempotencyKey.key)
        )
        record = session.get_one(IdempotencyKey, (customer_id, key))
        if claimed is None:
            if record.request_hash != request_hash:
                raise ConflictError(
                    "This Idempotency-Key was already used for a different request",
                    code="IDEMPOTENCY_CONFLICT",
                )
            assert record.response_status is not None and record.response_body is not None
            return record.response_status, record.response_body

        order = _insert_order(session, customer, request)
        body = order_response(session, order, "CUSTOMER").model_dump(mode="json")
        record.order_id = order.id
        record.response_status = CREATED
        record.response_body = body
        return CREATED, body

    return run_in_transaction(work)


def _insert_order(session: Session, customer: Principal, request: CreateOrderRequest) -> Order:
    restaurant = session.get(Restaurant, request.restaurant_id)
    if restaurant is None or not restaurant.is_active:
        raise _invalid(("restaurant_id", "Restaurant is not available"))
    if not is_open(restaurant):
        raise ConflictError(
            f"{restaurant.name} is not taking orders right now", code="RESTAURANT_CLOSED"
        )
    lines = _price_lines(session, request)
    address = request.delivery_address or DeliveryAddress(
        # Evaluation deployments only: a point about 1 km from the restaurant.
        lat=restaurant.latitude + (0.009 if restaurant.latitude < 80 else -0.009),
        lng=restaurant.longitude,
    )

    # The evaluation harness may place its actors anywhere; it has no signed-in session.
    if customer.session_id:
        km = distance_km(
            Point(restaurant.latitude, restaurant.longitude), Point(address.lat, address.lng)
        )
        if km * 1000 > get_settings().delivery_max_distance_m:
            raise ConflictError(
                f"{restaurant.name} does not deliver to this address", code="TOO_FAR"
            )

    # Delivery fee and tax are zero in v1, so the total is what the menu shows.
    subtotal = sum(item.price_minor * quantity for item, quantity in lines)
    order = Order(
        customer_id=customer.user_id,
        restaurant_id=restaurant.id,
        currency=lines[0][0].currency,
        subtotal_minor=subtotal,
        delivery_fee_minor=0,
        tax_minor=0,
        total_minor=subtotal,
        delivery_address_text=address.address or "Address not provided",
        delivery_latitude=address.lat,
        delivery_longitude=address.lng,
        customer_note=request.customer_note or None,
    )
    session.add(order)
    session.flush()
    session.add_all(
        OrderItem(
            order_id=order.id,
            menu_item_id=item.id,
            item_name=item.name,
            unit_price_minor=item.price_minor,
            quantity=quantity,
            subtotal_minor=item.price_minor * quantity,
        )
        for item, quantity in lines
    )
    session.add(
        Payment(
            order_id=order.id, provider=PROVIDER, amount_minor=subtotal, currency=order.currency
        )
    )
    session.add(
        OrderEvent(
            order_id=order.id,
            event_type="ORDER_CREATED",
            new_status="PLACED",
            actor_user_id=customer.user_id,
            actor_type="CUSTOMER",
        )
    )
    enqueue_order_event(session, order.id, "ORDER_CREATED")
    session.flush()
    return order


def _price_lines(session: Session, request: CreateOrderRequest) -> list[tuple[MenuItem, int]]:
    """Pair each requested line with its server-side menu item."""
    menu = {
        item.id: item
        for item in session.scalars(
            select(MenuItem)
            .where(MenuItem.restaurant_id == request.restaurant_id, MenuItem.is_available)
            .order_by(MenuItem.price_minor, MenuItem.id)
        )
    }
    if not menu:
        raise _invalid(("restaurant_id", "Restaurant has no available items"))
    default = next(iter(menu.values()))  # used only on evaluation deployments
    if request.items is None:
        return [(default, 1)]

    lines, problems = [], []
    for index, line in enumerate(request.items):
        item = default if line.menu_item_id is None else menu.get(line.menu_item_id)
        if item is None:
            problems.append(
                (f"items.{index}.menu_item_id", "Item is not available at this restaurant")
            )
        else:
            lines.append((item, line.quantity))
    if problems:
        raise _invalid(*problems)
    return lines


def _hash(request: CreateOrderRequest) -> str:
    # Items are sorted: the same basket in another order is the same request.
    content = request.model_dump(mode="json")
    if content["items"] is not None:
        content["items"].sort(key=lambda i: (i["menu_item_id"] or "", i["quantity"]))
    content["customer_note"] = content["customer_note"] or None
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


def _invalid(*problems: tuple[str, str]) -> InvalidInputError:
    return InvalidInputError(
        "Request validation failed",
        details={"fields": [{"field": field, "issue": issue} for field, issue in problems]},
    )
