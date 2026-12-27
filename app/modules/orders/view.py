import uuid
from collections import defaultdict
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.types import to_major
from app.models import Assignment, Order, OrderItem, Restaurant, Rider, User
from app.modules.catalog.photos import photo_url
from app.modules.orders.schemas import (
    ChosenOption,
    DeliveryAddress,
    OrderItemResponse,
    OrderResponse,
    OrderRestaurant,
)


def order_response(session: Session, order: Order, viewer_role: str) -> OrderResponse:
    return order_responses(session, [order], viewer_role)[0]


def order_responses(
    session: Session, orders: Sequence[Order], viewer_role: str
) -> list[OrderResponse]:
    """Four queries however many orders there are."""
    ids = [order.id for order in orders]
    items: dict[uuid.UUID, list[OrderItemResponse]] = defaultdict(list)
    for item in session.scalars(
        select(OrderItem).where(OrderItem.order_id.in_(ids)).order_by(OrderItem.id)
    ):
        items[item.order_id].append(
            OrderItemResponse(
                menu_item_id=item.menu_item_id,
                name=item.item_name,
                options=[
                    ChosenOption(id=o["id"], name=o["name"], price=to_major(o["price_minor"]))
                    for o in item.options
                ],
                quantity=item.quantity,
                unit_price=to_major(item.unit_price_minor),
                subtotal=to_major(item.subtotal_minor),
            )
        )
    riders: dict[uuid.UUID, tuple[uuid.UUID, str | None]] = {}
    for order_id, rider_id, name in session.execute(
        select(Assignment.order_id, Assignment.rider_id, User.full_name)
        .join(Rider, Rider.id == Assignment.rider_id)
        .join(User, User.id == Rider.user_id)
        .where(Assignment.order_id.in_(ids), Assignment.status != "CANCELLED")
    ):
        riders[order_id] = rider_id, _first(name)
    customers = {
        user_id: _first(name)
        for user_id, name in session.execute(
            select(User.id, User.full_name).where(
                User.id.in_({order.customer_id for order in orders})
            )
        )
    }
    restaurants = {
        restaurant.id: OrderRestaurant(
            name=restaurant.name,
            address=restaurant.address_text,
            lat=restaurant.latitude,
            lng=restaurant.longitude,
            photo_url=photo_url(restaurant.photo_id),
        )
        for restaurant in session.scalars(
            select(Restaurant).where(Restaurant.id.in_({order.restaurant_id for order in orders}))
        )
    }
    return [
        _response(
            order,
            viewer_role,
            items[order.id],
            riders.get(order.id, (None, None)),
            customers.get(order.customer_id),
            restaurants[order.restaurant_id],
        )
        for order in orders
    ]


def _first(name: str | None) -> str | None:
    """Strangers who meet at a door need a first name, not a full one."""
    return name.split()[0] if name and name.strip() else None


def _response(
    order: Order,
    viewer_role: str,
    items: list[OrderItemResponse],
    rider: tuple[uuid.UUID | None, str | None],
    customer_name: str | None,
    restaurant: OrderRestaurant,
) -> OrderResponse:
    """Built field by field, so a new database column is never exposed by accident."""
    address = DeliveryAddress(
        address=order.delivery_address_text,
        lat=order.delivery_latitude,
        lng=order.delivery_longitude,
    )
    return OrderResponse.model_validate(
        {
            "id": order.id,
            "status": order.status,
            "total": to_major(order.total_minor),
            "subtotal": to_major(order.subtotal_minor),
            "delivery_fee": to_major(order.delivery_fee_minor),
            "discount": to_major(order.discount_minor),
            "tax": to_major(order.tax_minor),
            "coupon_code": order.coupon_code,
            "currency": order.currency,
            "payment_status": order.payment_status,
            "restaurant_id": order.restaurant_id,
            "restaurant": restaurant,
            "rider_id": rider[0],
            "rider_name": rider[1],
            "customer_name": customer_name,
            "items": items,
            "delivery_address": None if viewer_role == "RESTAURANT" else address,
            "customer_note": order.customer_note,
            "uses_codes": order.pickup_code is not None,
            "pickup_code": order.pickup_code
            if viewer_role == "RIDER" and order.status == "READY"
            else None,
            "delivery_code": order.delivery_code
            if viewer_role == "CUSTOMER" and order.status == "PICKED_UP"
            else None,
            "cancellation_reason": order.cancellation_reason,
            "cancelled_by": order.cancelled_by,
            "created_at": order.created_at,
            "updated_at": order.updated_at,
            "accepted_at": order.accepted_at,
            "ready_by": order.ready_by,
            "ready_at": order.ready_at,
            "picked_up_at": order.picked_up_at,
            "delivered_at": order.delivered_at,
            "cancelled_at": order.cancelled_at,
        }
    )
