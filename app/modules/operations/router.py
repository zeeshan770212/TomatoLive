"""What the operations screen shows. Admins only."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import func, select

from app.api.types import UtcDatetime, errors
from app.infrastructure.database import transaction
from app.models import DispatchOffer, Order, Rider
from app.modules.auth.dependencies import Principal, require
from app.modules.locations.store import online_positions
from app.modules.orders.listing import FINISHED
from app.modules.orders.schemas import OrderResponse
from app.modules.orders.view import order_responses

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
