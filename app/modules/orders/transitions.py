"""Order status changes. Each is one transaction that starts by locking the order row."""

import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.errors import ConflictError, ForbiddenError
from app.infrastructure.database import run_in_transaction
from app.infrastructure.locks import RowLocks
from app.infrastructure.outbox import enqueue_order_event
from app.models import Assignment, Order, OrderEvent, Restaurant
from app.modules.auth.dependencies import Principal
from app.modules.dispatch.sessions import close_offer, database_now, open_session
from app.modules.orders.access import check_access, order_not_found
from app.modules.orders.codes import check_code
from app.modules.orders.schemas import OrderResponse
from app.modules.orders.state_machine import check_transition
from app.modules.orders.view import order_response
from app.modules.payments.refunds import request_refund


def change_status(
    principal: Principal,
    order_id: uuid.UUID,
    requested: str,
    reason: str | None = None,
    preparation_minutes: int | None = None,
    code: str | None = None,
) -> OrderResponse:
    def work(session: Session) -> OrderResponse | ConflictError:
        locks = RowLocks(session)
        order = locks.order(order_id)
        if order is None:
            raise order_not_found()
        check_access(session, principal, order)
        if principal.role == "ADMIN" and not principal.is_staff("OPERATIONS"):
            raise ForbiddenError("Your role may not change orders")
        if check_transition(order.status, requested, principal.role):
            # Staff can finish an order whose code is lost.
            if principal.role == "RIDER" and (
                refusal := _check_rider(session, locks, principal, order, code)
            ):
                return refusal
            _apply(session, locks, principal, order, requested, reason, preparation_minutes)
            session.flush()
        return order_response(session, order, principal.role)

    return _finish(run_in_transaction(work))


def _finish(result: OrderResponse | ConflictError) -> OrderResponse:
    if isinstance(result, ConflictError):  # returned until now, so that a wrong code is counted
        raise result
    return result


def _check_rider(
    session: Session, locks: RowLocks, principal: Principal, order: Order, code: str | None
) -> ConflictError | None:
    """The codes of an order that has them. `order` may move to the requested status."""
    if order.delivery_code is None:
        return None
    _own_assignment(locks, principal, order)
    if order.status == "READY":
        return ConflictError(
            "Show your pickup code to the restaurant, which confirms the pickup",
            code="CODE_REQUIRED",
        )
    now = database_now(session)
    return check_code(order, order.delivery_code, code, "customer", now)


def hand_over(principal: Principal, order_id: uuid.UUID, code: str) -> OrderResponse:
    """The restaurant confirms that the right rider took the food."""

    def work(session: Session) -> OrderResponse | ConflictError:
        locks = RowLocks(session)
        order = locks.order(order_id)
        if order is None:
            raise order_not_found()
        check_access(session, principal, order)
        if principal.role != "RESTAURANT":
            raise ForbiddenError("Only the restaurant can hand over the food")
        if order.status != "PICKED_UP":  # repeating it is harmless
            assignment = locks.active_assignment(order_id)
            if order.status != "READY" or assignment is None or order.pickup_code is None:
                raise ConflictError(
                    "This order is not waiting to be collected with a code",
                    code="INVALID_STATE_TRANSITION",
                    details={"current_status": order.status, "requested_status": "PICKED_UP"},
                )
            now = database_now(session)
            if refusal := check_code(order, order.pickup_code, code, "rider", now):
                return refusal
            order.picked_up_at = assignment.picked_up_at = now
            assignment.status = "PICKED_UP"
            details = {"code_checked": True}
            _record(session, order, "PICKED_UP", now, "RESTAURANT", principal.user_id, details)
            session.flush()
        return order_response(session, order, principal.role)

    return _finish(run_in_transaction(work))


def _apply(
    session: Session,
    locks: RowLocks,
    principal: Principal,
    order: Order,
    requested: str,
    reason: str | None,
    preparation_minutes: int | None,
) -> None:
    details: dict[str, Any] = {"admin_override": True} if principal.role == "ADMIN" else {}

    if requested == "ACCEPTED":
        _require_payment(order)
        now = database_now(session)
        order.accepted_at = now
        minutes = preparation_minutes
        if minutes is None:
            minutes = session.get_one(Restaurant, order.restaurant_id).preparation_minutes
        order.ready_by = now + timedelta(minutes=minutes)
        details["preparation_minutes"] = minutes
    elif requested == "READY":
        _require_payment(order)
        now = database_now(session)
        order.ready_at = now
        # The worker reacts to ORDER_READY; nothing is dispatched inside this request.
        open_session(session, order.id, now)
    elif requested == "PICKED_UP":
        assignment = _own_assignment(locks, principal, order)
        now = database_now(session)
        order.picked_up_at = assignment.picked_up_at = now
        assignment.status = "PICKED_UP"
    elif requested == "DELIVERED":
        assignment = _own_assignment(locks, principal, order)
        rider = locks.rider(assignment.rider_id)
        assert rider is not None
        now = database_now(session)
        order.delivered_at = assignment.completed_at = now
        assignment.status = "COMPLETED"
        rider.active_order_count -= 1
    else:
        cancel(session, locks, order, principal.role, principal.user_id, reason, details)
        return
    _record(session, order, requested, now, principal.role, principal.user_id, details)


def _record(
    session: Session,
    order: Order,
    requested: str,
    now: datetime,
    actor_type: str,
    actor_user_id: uuid.UUID | None,
    details: dict[str, Any],
) -> None:
    previous = order.status
    order.status = requested
    order.updated_at = now
    order.version += 1
    session.add(
        OrderEvent(
            order_id=order.id,
            event_type="ORDER_CANCELLED" if requested == "CANCELLED" else "STATUS_CHANGED",
            previous_status=previous,
            new_status=requested,
            actor_user_id=actor_user_id,
            actor_type=actor_type,
            details=details,
        )
    )
    enqueue_order_event(session, order.id, f"ORDER_{requested}")


def cancel(
    session: Session,
    locks: RowLocks,
    order: Order,
    actor_type: str,
    actor_user_id: uuid.UUID | None,
    reason: str | None,
    details: dict[str, Any],
) -> None:
    """Close everything dispatch may have opened, releasing rider capacity exactly once.

    The caller holds the order's lock and has checked that it may still be cancelled.
    """
    payment = locks.settled_payment(order.id)
    dispatch = locks.dispatch_session(order.id)
    offer = locks.pending_offer(order.id)
    assignment = locks.active_assignment(order.id)
    rider = locks.rider(assignment.rider_id) if assignment else None
    now = database_now(session)

    if dispatch:
        dispatch.status = "CANCELLED"
        dispatch.next_attempt_at = None
    if offer:
        close_offer(offer, "CANCELLED", now, None)
    if assignment and rider:
        assignment.status = "CANCELLED"
        assignment.cancelled_at = now
        assignment.release_reason = "ORDER_CANCELLED"
        rider.active_order_count -= 1

    order.cancelled_at = now
    order.cancelled_by = actor_type
    order.cancelled_by_user_id = actor_user_id
    order.cancellation_reason = reason
    if payment and payment.status == "SUCCEEDED":
        request_refund(session, payment)
    if reason:
        details = {**details, "reason": reason}
    _record(session, order, "CANCELLED", now, actor_type, actor_user_id, details)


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
