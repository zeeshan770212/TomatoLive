"""Everything support may say about an order, read once from PostgreSQL and Redis.

Reading once means the answer, its evidence, and the check on the AI's wording all agree.
"""

import math
import uuid
from dataclasses import dataclass
from datetime import datetime

from redis.exceptions import RedisError
from sqlalchemy import select

from app.infrastructure.database import transaction
from app.models import Assignment, DispatchOffer, DispatchSession, Order, Payment, Restaurant
from app.modules.auth.dependencies import Principal
from app.modules.dispatch.sessions import database_now
from app.modules.locations.store import LastPosition, last_position
from app.modules.orders.access import check_access, order_not_found
from app.modules.tracking.eta import Estimate, Point, distance_km, estimate


@dataclass(frozen=True)
class Facts:
    order_id: uuid.UUID
    status: str
    payment_status: str
    now: datetime
    placed_at: datetime
    paid_at: datetime | None
    accepted_at: datetime | None
    ready_at: datetime | None
    assigned_at: datetime | None
    picked_up_at: datetime | None
    delivered_at: datetime | None
    cancelled_at: datetime | None
    offers_sent: int
    offers_expired: int
    search_status: str | None
    # Present only while a rider is carrying out the order.
    rider: LastPosition | None
    location_readable: bool
    rider_to_customer_km: float | None
    eta: Estimate | None
    ready_by: datetime | None = None
    cancelled_by: str | None = None

    @property
    def rider_assigned(self) -> bool:
        return self.assigned_at is not None

    @property
    def food_minutes(self) -> int | None:
        """Until the time the restaurant promised, while it is cooking and not yet late."""
        if self.status != "ACCEPTED" or self.ready_by is None or self.ready_by <= self.now:
            return None
        return math.ceil((self.ready_by - self.now).total_seconds() / 60)

    @property
    def finished(self) -> bool:
        return self.status in ("DELIVERED", "CANCELLED")


def latest_order_id(customer_id: uuid.UUID) -> uuid.UUID:
    with transaction() as session:
        order_id = session.scalar(
            select(Order.id)
            .where(Order.customer_id == customer_id)
            .order_by(Order.created_at.desc())
            .limit(1)
        )
    if order_id is None:
        raise order_not_found()
    return order_id


def load_facts(principal: Principal, order_id: uuid.UUID) -> Facts:
    """Raises unless the caller may see the order, so nothing later can leak another one."""
    with transaction() as session:
        order = session.get(Order, order_id)
        if order is None:
            raise order_not_found()
        check_access(session, principal, order)
        restaurant = session.get_one(Restaurant, order.restaurant_id)
        assignment = session.scalars(
            select(Assignment)
            .where(Assignment.order_id == order_id)
            .order_by(Assignment.assigned_at.desc())
            .limit(1)
        ).one_or_none()
        paid_at = session.scalar(
            select(Payment.succeeded_at)
            .where(Payment.order_id == order_id, Payment.succeeded_at.is_not(None))
            .limit(1)
        )
        offers = session.scalars(
            select(DispatchOffer.status).where(DispatchOffer.order_id == order_id)
        ).all()
        search_status = session.scalar(
            select(DispatchSession.status).where(DispatchSession.order_id == order_id)
        )
        now = database_now(session)

    pickup = Point(restaurant.latitude, restaurant.longitude)
    customer = Point(order.delivery_latitude, order.delivery_longitude)
    rider: LastPosition | None = None
    readable = True
    if assignment and assignment.status in ("ASSIGNED", "PICKED_UP"):
        try:
            rider = last_position(assignment.rider_id)
        except RedisError:
            readable = False  # say so rather than guess; the rest is still known
    usable = rider if rider and not rider.is_stale and not rider.low_accuracy else None
    here = Point(usable.lat, usable.lng) if usable else None
    return Facts(
        order_id=order_id,
        status=order.status,
        payment_status=order.payment_status,
        now=now,
        placed_at=order.created_at,
        paid_at=paid_at,
        accepted_at=order.accepted_at,
        ready_at=order.ready_at,
        assigned_at=assignment.assigned_at if assignment else None,
        picked_up_at=order.picked_up_at,
        delivered_at=order.delivered_at,
        cancelled_at=order.cancelled_at,
        offers_sent=len(offers),
        offers_expired=offers.count("EXPIRED"),
        search_status=search_status,
        rider=rider,
        location_readable=readable,
        rider_to_customer_km=round(distance_km(here, customer), 1) if here else None,
        eta=estimate(here, pickup, customer, picked_up=order.status == "PICKED_UP")
        if here
        else None,
        ready_by=order.ready_by,
        cancelled_by=order.cancelled_by,
    )
