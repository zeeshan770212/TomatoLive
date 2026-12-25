"""Order status changes. Each is one transaction that starts by locking the order row."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.errors import ConflictError, ForbiddenError
from app.infrastructure.database import run_in_transaction
from app.infrastructure.locks import RowLocks
from app.infrastructure.outbox import enqueue_order_event
from app.models import Assignment, DispatchSession, Order, OrderEvent
from app.modules.auth.dependencies import Principal
from app.modules.orders.access import check_access, order_not_found
from app.modules.orders.schemas import OrderResponse
from app.modules.orders.state_machine import check_transition
from app.modules.orders.view import order_response


def change_status(
    principal: Principal, order_id: uuid.UUID, requested: str, reason: str | None
) -> OrderResponse:
    def work(session: Session) -> OrderResponse:
        locks = RowLocks(session)
        order = locks.order(order_id)
        if order is None:
            raise order_not_found()
        check_access(session, principal, order)
        if check_transition(order.status, requested, principal.role):
            _apply(session, locks, principal, order, requested, reason)
            session.flush()
        return order_response(session, order, principal.role)

    return run_in_transaction(work)


def _apply(
    session: Session,
    locks: RowLocks,
    principal: Principal,
    order: Order,
    requested: str,
    reason: str | None,
) -> None:
    previous = order.status
    details: dict[str, Any] = {"admin_override": True} if principal.role == "ADMIN" else {}

    if requested == "ACCEPTED":
        _require_payment(order)
        now = _now(session)
        order.accepted_at = now
    elif requested == "READY":
        _require_payment(order)
        now = _now(session)
        order.ready_at = now
        # The worker reacts to ORDER_READY; nothing is dispatched inside this request.
        session.add(
            DispatchSession(
                order_id=order.id,
                search_radius_m=get_settings().dispatch_initial_radius_m,
                next_attempt_at=now,
            )
        )
    elif requested == "PICKED_UP":
        assignment = _own_assignment(locks, principal, order)
        now = _now(session)
        order.picked_up_at = assignment.picked_up_at = now
        assignment.status = "PICKED_UP"
    elif requested == "DELIVERED":
        assignment = _own_assignment(locks, principal, order)
        rider = locks.rider(assignment.rider_id)
        assert rider is not None
        now = _now(session)
        order.delivered_at = assignment.completed_at = now
        assignment.status = "COMPLETED"
        rider.active_order_count -= 1
    else:
        now = _cancel(session, locks, principal, order, reason)
        if reason:
            details["reason"] = reason

    order.status = requested
    order.updated_at = now
    order.version += 1
    session.add(
        OrderEvent(
            order_id=order.id,
            event_type="ORDER_CANCELLED" if requested == "CANCELLED" else "STATUS_CHANGED",
            previous_status=previous,
            new_status=requested,
            actor_user_id=principal.user_id,
            actor_type=principal.role,
            details=details,
        )
    )
    enqueue_order_event(session, order.id, f"ORDER_{requested}")


def _cancel(
    session: Session, locks: RowLocks, principal: Principal, order: Order, reason: str | None
) -> datetime:
    """Close everything dispatch may have opened, releasing rider capacity exactly once."""
    dispatch = locks.dispatch_session(order.id)
    offer = locks.pending_offer(order.id)
    assignment = locks.active_assignment(order.id)
    rider = locks.rider(assignment.rider_id) if assignment else None
    now = _now(session)

    if dispatch:
        dispatch.status = "CANCELLED"
        dispatch.next_attempt_at = None
    if offer:
        offer.status = "CANCELLED"
        offer.responded_at = now
    if assignment and rider:
        assignment.status = "CANCELLED"
        assignment.cancelled_at = now
        assignment.release_reason = "ORDER_CANCELLED"
        rider.active_order_count -= 1

    order.cancelled_at = now
    order.cancelled_by_user_id = principal.user_id
    order.cancellation_reason = reason
    if order.payment_status == "SUCCEEDED":
        enqueue_order_event(session, order.id, "REFUND_REQUIRED")
    return now


def _require_payment(order: Order) -> None:
    if order.payment_status != "SUCCEEDED":
        raise ConflictError(
            "The order cannot be accepted until payment succeeds",
            code="PAYMENT_REQUIRED",
            details={"payment_status": order.payment_status},
        )


def _own_assignment(locks: RowLocks, principal: Principal, order: Order) -> Assignment:
    assignment = locks.active_assignment(order.id)
    if principal.role == "ADMIN":
        if assignment is None:
            raise ConflictError("No rider is assigned to this order", code="RIDER_UNAVAILABLE")
    elif assignment is None or assignment.rider_id != principal.rider_id:
        raise ForbiddenError("You are not the rider assigned to this order")
    return assignment


def _now(session: Session) -> datetime:
    """Database time, read once every lock is held."""
    now: datetime = session.scalars(select(func.clock_timestamp())).one()
    return now
