"""What the operations screen shows. Admins only."""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.api.types import Limit, Money, Offset, UtcDatetime, errors, page, to_major
from app.infrastructure.database import transaction
from app.models import DispatchOffer, Order, Payment, Restaurant, Rider
from app.modules.auth.dependencies import Principal, require, require_staff
from app.modules.dispatch.surge import surging_restaurants
from app.modules.locations.store import online_positions
from app.modules.orders.listing import FINISHED
from app.modules.orders.schemas import OrderResponse
from app.modules.orders.view import order_responses
from app.modules.payments import refunds
from app.modules.staff.router import audit

router = APIRouter(prefix="/api/operations", tags=["operations"])

MAX_ACTIVE = 200


class RiderOnMap(BaseModel):
    id: uuid.UUID
    lat: float
    lng: float
    active_orders: int
    capacity: int


class Overview(BaseModel):
    at: UtcDatetime
    active_by_status: dict[str, int]
    delivered_24h: int
    cancelled_24h: int
    offers_expired_24h: int
    average_delivery_minutes_24h: float | None
    batched_24h: int = Field(description="Orders that joined a rider's trip")
    surging: list[str] = Field(description="Restaurants with more waiting food than free riders")
    riders_online: int
    riders: list[RiderOnMap]
    active_orders: list[OrderResponse]


@router.get("/overview", summary="Live picture of the city", responses=errors(401, 403, 503))
def overview(_: Annotated[Principal, Depends(require("ADMIN"))]) -> Overview:
    """Counts, online riders, and the 200 oldest unfinished orders."""
    positions = {uuid.UUID(member): point for member, point in online_positions().items()}
    with transaction() as session:
        now = session.scalars(select(func.clock_timestamp())).one()
        day = now - func.make_interval(0, 0, 0, 0, 24)
        by_status = {
            row[0]: row[1]
            for row in session.execute(
                select(Order.status, func.count())
                .where(Order.status.not_in(FINISHED))
                .group_by(Order.status)
            )
        }
        delivered, minutes = session.execute(
            select(
                func.count(), func.avg(func.extract("epoch", Order.delivered_at - Order.created_at))
            ).where(Order.delivered_at > day)
        ).one()
        cancelled = session.scalar(select(func.count(Order.id)).where(Order.cancelled_at > day))
        expired = session.scalar(
            select(func.count(DispatchOffer.id)).where(
                DispatchOffer.status == "EXPIRED", DispatchOffer.offered_at > day
            )
        )
        batched = session.scalar(
            select(func.count(DispatchOffer.id)).where(
                DispatchOffer.status == "ACCEPTED",
                DispatchOffer.batched_with_order_id.is_not(None),
                DispatchOffer.offered_at > day,
            )
        )
        riders = session.scalars(select(Rider).where(Rider.id.in_(positions))).all()
        orders = session.scalars(
            select(Order)
            .where(Order.status.not_in(FINISHED))
            .order_by(Order.created_at)
            .limit(MAX_ACTIVE)
        ).all()
        active = order_responses(session, orders, "ADMIN")
    return Overview(
        at=now,
        active_by_status=by_status,
        delivered_24h=delivered,
        cancelled_24h=cancelled or 0,
        offers_expired_24h=expired or 0,
        average_delivery_minutes_24h=round(float(minutes) / 60, 1) if minutes else None,
        batched_24h=batched or 0,
        surging=surging_restaurants(),
        riders_online=len(riders),
        riders=[
            RiderOnMap(
                id=rider.id,
                lat=positions[rider.id][0],
                lng=positions[rider.id][1],
                active_orders=rider.active_order_count,
                capacity=rider.capacity,
            )
            for rider in riders
        ],
        active_orders=active,
    )


class Refund(BaseModel):
    id: uuid.UUID
    order_id: uuid.UUID
    restaurant: str
    amount: Money
    why: str | None = Field(description="Why the order was cancelled")
    status: Literal["PENDING", "PROCESSED", "FAILED"]
    problem: str | None = Field(description="What the payment provider said, if it refused")
    payment_reference: str | None = Field(description="To find the payment at the provider")
    requested_at: UtcDatetime
    refunded_at: UtcDatetime | None


class Refunds(BaseModel):
    refunds: list[Refund]
    has_more: bool


@router.get("/refunds", summary="Money going back to customers", responses=errors(401, 403))
def list_refunds(
    _: Annotated[Principal, Depends(require("ADMIN"))], limit: Limit = 50, offset: Offset = 0
) -> Refunds:
    """Refused refunds first, because they need someone; then the newest."""
    with transaction() as session:
        rows = session.execute(
            _REFUNDS.order_by(
                Payment.refund_status != "FAILED", Payment.refund_requested_at.desc(), Payment.id
            )
            .limit(limit + 1)
            .offset(offset)
        ).all()
    shown, has_more = page(rows, limit)
    return Refunds(refunds=[_refund(*row) for row in shown], has_more=has_more)


@router.post(
    "/refunds/{payment_id}/retry",
    summary="Try a refused refund again",
    responses=errors(401, 403, 404, 409),
)
def retry_refund(
    payment_id: uuid.UUID, staff: Annotated[Principal, Depends(require_staff("OPERATIONS"))]
) -> Refund:
    with transaction() as session:
        payment = refunds.retry(session, payment_id)
        audit(session, staff, "refund.retry", "order", payment.order_id)
        session.flush()
        return _refund(*session.execute(_REFUNDS.where(Payment.id == payment_id)).one())


_REFUNDS = (
    select(Payment, Order.cancellation_reason, Restaurant.name)
    .join(Order, Order.id == Payment.order_id)
    .join(Restaurant, Restaurant.id == Order.restaurant_id)
    .where(Payment.refund_status.is_not(None))
)


def _refund(payment: Payment, why: str | None, restaurant: str) -> Refund:
    return Refund.model_validate(
        {
            "id": payment.id,
            "order_id": payment.order_id,
            "restaurant": restaurant,
            "amount": to_major(payment.amount_minor),
            "why": why,
            "status": payment.refund_status,
            "problem": payment.refund_error,
            "payment_reference": payment.provider_payment_id,
            "requested_at": payment.refund_requested_at,
            "refunded_at": payment.refunded_at,
        }
    )
