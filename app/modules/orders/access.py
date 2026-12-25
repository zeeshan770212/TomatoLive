"""Which orders a caller may see. Every order endpoint goes through here."""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import ForbiddenError, NotFoundError
from app.models import Assignment, Order
from app.modules.auth.dependencies import Principal


def order_not_found() -> NotFoundError:
    return NotFoundError("Order not found", code="ORDER_NOT_FOUND")


def check_access(session: Session, principal: Principal, order: Order) -> None:
    match principal.role:
        case "ADMIN":
            allowed = True
        case "CUSTOMER":
            allowed = order.customer_id == principal.user_id
        case "RESTAURANT":
            allowed = order.restaurant_id == principal.restaurant_id
        case "RIDER":
            allowed = _was_assigned(session, order.id, principal.rider_id)
        case _:
            allowed = False
    if not allowed:
        raise ForbiddenError("You do not have access to this order")


def _was_assigned(session: Session, order_id: uuid.UUID, rider_id: uuid.UUID | None) -> bool:
    query = select(Assignment.id).where(
        Assignment.order_id == order_id, Assignment.rider_id == rider_id
    )
    return session.scalar(query.limit(1)) is not None
