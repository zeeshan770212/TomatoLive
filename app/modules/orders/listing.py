"""The caller's own orders, newest first."""

from sqlalchemy import ColumnElement, false, select, true

from app.infrastructure.database import transaction
from app.models import Assignment, Order
from app.modules.auth.dependencies import Principal
from app.modules.orders.schemas import OrderResponse
from app.modules.orders.view import order_responses

FINISHED = ("DELIVERED", "CANCELLED")


def list_orders(principal: Principal, active: bool | None, limit: int) -> list[OrderResponse]:
    query = select(Order).where(_visible(principal))
    if active is not None:
        query = query.where(Order.status.not_in(FINISHED) if active else Order.status.in_(FINISHED))
    with transaction() as session:
        orders = session.scalars(
            query.order_by(Order.created_at.desc(), Order.id).limit(limit)
        ).all()
        return order_responses(session, orders, principal.role)


def _visible(principal: Principal) -> ColumnElement[bool]:
    """The same rule as `check_access`, as a filter."""
    match principal.role:
        case "ADMIN":
            return true()
        case "CUSTOMER":
            return Order.customer_id == principal.user_id
        case "RESTAURANT":
            return Order.restaurant_id == principal.restaurant_id
        case "RIDER":
            return Order.id.in_(
                select(Assignment.order_id).where(Assignment.rider_id == principal.rider_id)
            )
        case _:
            return false()
