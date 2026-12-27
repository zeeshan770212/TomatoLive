"""Two orders on one route for one rider (Document 04, Section 8.8).

A rider still on the way to collect an order can take a second one from the same place, if the
two customers are in the same direction. This only suggests riders. The offer is made and
accepted like any other, so the locks and capacity rules are the same.
"""

import uuid
from collections.abc import Set
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.infrastructure.database import transaction
from app.models import Assignment, Order, Restaurant, Rider
from app.modules.locations.store import NearbyRider, nearby_online
from app.modules.tracking.eta import Point, distance_km

SAME_PICKUP_M = 300
# Further away, the food would wait longer than batching saves.
RIDER_WITHIN_M = 2000
DEGREE_M = 111_195


@dataclass(frozen=True)
class Partner:
    rider: NearbyRider
    order_id: uuid.UUID
    detour_m: float


def detour_m(pickup: Point, first: Point, second: Point) -> float:
    """How much longer the later customer's food travels than if it had come directly.

    The rider visits the two in whichever order is shorter; the earlier one loses nothing.
    """
    a, b = distance_km(pickup, first), distance_km(pickup, second)
    between = distance_km(first, second)
    return 1000 * (a + between - b if a <= b else b + between - a)


def partners(order_id: uuid.UUID, tried: Set[uuid.UUID], surge: bool) -> list[Partner]:
    """Online riders who can add this order to their trip, smallest detour first."""
    settings = get_settings()
    if not settings.dispatch_batching_enabled:
        return []
    limit = settings.dispatch_batch_max_detour_m * (2 if surge else 1)
    with transaction() as session:
        order = session.get_one(Order, order_id)
        restaurant = session.get_one(Restaurant, order.restaurant_id)
        pickup = Point(restaurant.latitude, restaurant.longitude)
        door = Point(order.delivery_latitude, order.delivery_longitude)
        margin = SAME_PICKUP_M / DEGREE_M  # a rough band; the exact distance is checked below
        rows = session.execute(
            select(
                Rider.id,
                Order.id,
                Order.delivery_latitude,
                Order.delivery_longitude,
                Restaurant.latitude,
                Restaurant.longitude,
            )
            .join(Assignment, Assignment.rider_id == Rider.id)
            .join(Order, Order.id == Assignment.order_id)
            .join(Restaurant, Restaurant.id == Order.restaurant_id)
            .where(
                Assignment.status == "ASSIGNED",
                Order.status == "READY",
                Order.id != order_id,
                Rider.active_order_count == 1,
                Rider.capacity > 1,
                Rider.is_enabled,
                Rider.is_accepting_orders,
                Restaurant.latitude.between(pickup.lat - margin, pickup.lat + margin),
            )
        ).all()
    detours = {
        rider_id: (detour_m(pickup, Point(lat, lng), door), other)
        for rider_id, other, lat, lng, from_lat, from_lng in rows
        if rider_id not in tried
        and distance_km(pickup, Point(from_lat, from_lng)) * 1000 <= SAME_PICKUP_M
    }
    detours = {rider_id: found for rider_id, found in detours.items() if found[0] <= limit}
    if not detours:
        return []
    online = nearby_online(pickup.lat, pickup.lng, RIDER_WITHIN_M, 1000)
    found = [
        Partner(r, detours[r.rider_id][1], detours[r.rider_id][0])
        for r in online
        if r.rider_id in detours
    ]
    return sorted(found, key=lambda p: (p.detour_m, p.rider.distance_m, p.rider.rider_id))


def still_collecting(session: Session, rider_id: uuid.UUID, order_id: uuid.UUID) -> bool:
    """Whether the rider has yet to pick up the order this one would join."""
    return (
        session.scalar(
            select(Assignment.id).where(
                Assignment.rider_id == rider_id,
                Assignment.order_id == order_id,
                Assignment.status == "ASSIGNED",
            )
        )
        is not None
    )
