from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.types import to_major
from app.models import Assignment, Order, OrderItem
from app.modules.orders.schemas import DeliveryAddress, OrderItemResponse, OrderResponse


def order_response(session: Session, order: Order, viewer_role: str) -> OrderResponse:
    """Built field by field, so a new database column is never exposed by accident."""
    items = session.scalars(
        select(OrderItem).where(OrderItem.order_id == order.id).order_by(OrderItem.id)
    )
    rider_id = session.scalar(
        select(Assignment.rider_id)
        .where(Assignment.order_id == order.id, Assignment.status != "CANCELLED")
        .limit(1)
    )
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
            "rider_id": rider_id,
            "items": [
                OrderItemResponse(
                    menu_item_id=item.menu_item_id,
                    name=item.item_name,
                    quantity=item.quantity,
                    unit_price=to_major(item.unit_price_minor),
                    subtotal=to_major(item.subtotal_minor),
                )
                for item in items
            ],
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
