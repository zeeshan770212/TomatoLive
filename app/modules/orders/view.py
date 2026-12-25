import uuid
from collections import defaultdict
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.types import to_major
from app.models import Assignment, Order, OrderItem, Restaurant
from app.modules.orders.schemas import (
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
    """Three queries however many orders there are."""
    ids = [order.id for order in orders]
    items: dict[uuid.UUID, list[OrderItemResponse]] = defaultdict(list)
    for item in session.scalars(
        select(OrderItem).where(OrderItem.order_id.in_(ids)).order_by(OrderItem.id)
    ):
        items[item.order_id].append(
            OrderItemResponse(
                menu_item_id=item.menu_item_id,
                name=item.item_name,
                quantity=item.quantity,
                unit_price=to_major(item.unit_price_minor),
                subtotal=to_major(item.subtotal_minor),
            )
        )
    riders: dict[uuid.UUID, uuid.UUID] = {}
    for order_id, rider_id in session.execute(
        select(Assignment.order_id, Assignment.rider_id).where(
            Assignment.order_id.in_(ids), Assignment.status != "CANCELLED"
        )
    ):
        riders[order_id] = rider_id
    restaurants = {
        restaurant.id: OrderRestaurant(
            name=restaurant.name,
            address=restaurant.address_text,
            lat=restaurant.latitude,
            lng=restaurant.longitude,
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
            riders.get(order.id),
            restaurants[order.restaurant_id],
        )
        for order in orders
    ]


def _response(
    order: Order,
    viewer_role: str,
    items: list[OrderItemResponse],
    rider_id: uuid.UUID | None,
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
            "currency": order.currency,
            "payment_status": order.payment_status,
            "restaurant_id": order.restaurant_id,
            "restaurant": restaurant,
            "rider_id": rider_id,
            "items": items,
            "delivery_address": None if viewer_role == "RESTAURANT" else address,
            "customer_note": order.customer_note,
            "cancellation_reason": order.cancellation_reason,
            "created_at": order.created_at,
            "updated_at": order.updated_at,
            "accepted_at": order.accepted_at,
            "ready_at": order.ready_at,
            "picked_up_at": order.picked_up_at,
            "delivered_at": order.delivered_at,
            "cancelled_at": order.cancelled_at,
        }
    )
