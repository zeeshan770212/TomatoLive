"""Everything the rider app shows, in one read."""

import uuid
from datetime import datetime

from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.api.types import Money, UtcDatetime, to_major
from app.infrastructure.database import transaction
from app.models import Assignment, DispatchOffer, Order, Restaurant, Rider
from app.modules.auth.dependencies import Principal
from app.modules.locations.store import last_position
from app.modules.orders.schemas import OrderResponse
from app.modules.orders.view import order_responses


class Stop(BaseModel):
    lat: float
    lng: float


class PickupStop(Stop):
    name: str
    address: str


class OfferDetails(BaseModel):
    """No customer address or note: the rider gets those once the order is theirs."""

    offer_id: uuid.UUID
    order_id: uuid.UUID
    offered_at: UtcDatetime
    expires_at: UtcDatetime
    distance_to_pickup_m: int | None
    total: Money
    pickup: PickupStop
    dropoff: Stop
    batched_with_order_id: uuid.UUID | None = Field(
        description="The rider's current order that this one shares a route with"
    )


class RiderDashboard(BaseModel):
    rider_id: uuid.UUID
    capacity: int
    accepting_orders: bool
    online: bool
    position: Stop | None
    delivered_today: int
    server_time: UtcDatetime
    offers: list[OfferDetails]
    orders: list[OrderResponse]


def load(rider_id: uuid.UUID) -> RiderDashboard:
    with transaction() as session:
        now: datetime = session.scalars(select(func.clock_timestamp())).one()
        rider = session.get_one(Rider, rider_id)
        offers = session.execute(
            select(DispatchOffer, Order, Restaurant)
            .join(Order, Order.id == DispatchOffer.order_id)
            .join(Restaurant, Restaurant.id == Order.restaurant_id)
            .where(
                DispatchOffer.rider_id == rider_id,
                DispatchOffer.status == "PENDING",
                DispatchOffer.expires_at > now,
            )
            .order_by(DispatchOffer.offered_at)
        ).all()
        orders = session.scalars(
            select(Order)
            .join(Assignment, Assignment.order_id == Order.id)
            .where(
                Assignment.rider_id == rider_id, Assignment.status.in_(("ASSIGNED", "PICKED_UP"))
            )
            .order_by(Assignment.assigned_at)
        ).all()
        delivered_today = session.scalar(
            select(func.count())
            .select_from(Assignment)
            .where(
                Assignment.rider_id == rider_id,
                Assignment.status == "COMPLETED",
                Assignment.completed_at > now - func.make_interval(0, 0, 0, 0, 24),
            )
        )
        current = order_responses(session, orders, "RIDER")
    position = last_position(rider_id)
    return RiderDashboard(
        rider_id=rider_id,
        capacity=rider.capacity,
        accepting_orders=rider.is_accepting_orders,
        online=position is not None and not position.is_stale,
        position=Stop(lat=position.lat, lng=position.lng) if position else None,
        delivered_today=delivered_today or 0,
        server_time=now,
        offers=[
            OfferDetails(
                offer_id=offer.id,
                order_id=order.id,
                offered_at=offer.offered_at,
                expires_at=offer.expires_at,
                distance_to_pickup_m=offer.distance_m,
                total=to_major(order.total_minor),
                pickup=PickupStop(
                    name=restaurant.name,
                    address=restaurant.address_text,
                    lat=restaurant.latitude,
                    lng=restaurant.longitude,
                ),
                dropoff=Stop(lat=order.delivery_latitude, lng=order.delivery_longitude),
                batched_with_order_id=offer.batched_with_order_id,
            )
            for offer, order, restaurant in offers
        ],
        orders=current,
    )


def set_accepting(rider: Principal, accepting: bool) -> None:
    """Stops new offers at once. Orders already accepted are unaffected."""
    with transaction() as session:
        session.get_one(Rider, rider.rider_id, with_for_update=True).is_accepting_orders = accepting
