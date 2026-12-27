"""The caller's own orders, newest first."""

import uuid

from sqlalchemy import ColumnElement, false, select, true, tuple_

from app.api.types import page
from app.infrastructure.database import transaction
from app.models import Assignment, Order
from app.modules.auth.dependencies import Principal
from app.modules.orders.access import order_not_found
from app.modules.orders.schemas import OrdersResponse
from app.modules.orders.view import order_responses

FINISHED = ("DELIVERED", "CANCELLED")


def list_orders(
    principal: Principal, active: bool | None, limit: int, after: uuid.UUID | None
) -> OrdersResponse:
    query = select(Order).where(_visible(principal))
    if active is not None:
        query = query.where(Order.status.not_in(FINISHED) if active else Order.status.in_(FINISHED))
    with transaction() as session:
        if after:
            last = session.scalar(
                select(Order.created_at).where(Order.id == after, _visible(principal))
            )
            if last is None:
                raise order_not_found()
            query = query.where(tuple_(Order.created_at, Order.id) < (last, after))
        orders = session.scalars(
            query.order_by(Order.created_at.desc(), Order.id.desc()).limit(limit + 1)
        ).all()
        shown, has_more = page(orders, limit)
        return OrdersResponse(
            orders=order_responses(session, shown, principal.role), has_more=has_more
        )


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
