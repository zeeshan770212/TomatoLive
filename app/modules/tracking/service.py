"""Durable facts a stream needs, read from PostgreSQL."""

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select

from app.infrastructure.database import transaction
from app.models import Assignment, Order, Restaurant
from app.modules.auth.dependencies import Principal
from app.modules.orders.access import check_access, order_not_found
from app.modules.tracking.eta import Point


@dataclass
class TrackedOrder:
    order_id: uuid.UUID
    status: str
    restaurant: Point
    customer: Point
    rider_id: str | None
    assignment_status: str | None
    assigned_at: datetime | None


def load_order(principal: Principal, order_id: uuid.UUID) -> TrackedOrder:
    """Raises unless the caller may see the order."""
    with transaction() as session:
        order = session.get(Order, order_id)
        if order is None:
            raise order_not_found()
        check_access(session, principal, order)
        restaurant = session.get_one(Restaurant, order.restaurant_id)
        assignment = session.scalars(
            select(Assignment)
            .where(Assignment.order_id == order_id, Assignment.status != "CANCELLED")
            .limit(1)
        ).one_or_none()
        return TrackedOrder(
            order_id=order_id,
            status=order.status,
            restaurant=Point(restaurant.latitude, restaurant.longitude),
            customer=Point(order.delivery_latitude, order.delivery_longitude),
            rider_id=str(assignment.rider_id) if assignment else None,
            assignment_status=assignment.status if assignment else None,
            assigned_at=assignment.assigned_at if assignment else None,
        )
