"""When a part of the city has more waiting food than free riders (Document 04, Section 8.9).

During a surge, dispatch looks further for riders and accepts longer detours for batching.
Outside one, nothing changes.
"""

import uuid

from sqlalchemy import func, select

from app.config import get_settings
from app.infrastructure.database import transaction
from app.models import DispatchOffer, DispatchSession, Order, Restaurant, Rider
from app.modules.locations.store import nearby_online
from app.modules.tracking.eta import Point, distance_km

MOST_RIDERS = 1000


def is_surging(lat: float, lng: float) -> bool:
    """More orders wait for a rider around here than riders within reach could still take."""
    settings = get_settings()
    return settings.dispatch_surge_enabled and _short_of_riders(lat, lng, _waiting())


def _short_of_riders(
    lat: float, lng: float, places: list[tuple[uuid.UUID, str, Point, int]]
) -> bool:
    settings = get_settings()
    here = Point(lat, lng)
    waiting = sum(
        count
        for _, _, at, count in places
        if distance_km(here, at) * 1000 <= settings.dispatch_initial_radius_m
    )
    # Almost always false, so most searches cost one small query more.
    if waiting < settings.dispatch_surge_min_waiting:
        return False
    riders = nearby_online(lat, lng, settings.dispatch_max_radius_m, MOST_RIDERS)
    return waiting > _free_slots([r.rider_id for r in riders])


def surging_restaurants() -> list[str]:
    """For the operations screen."""
    if not get_settings().dispatch_surge_enabled:
        return []
    places = _waiting()
    return sorted({p[1] for p in places if _short_of_riders(p[2].lat, p[2].lng, places)})


def _waiting() -> list[tuple[uuid.UUID, str, Point, int]]:
    """Restaurants whose food waits for a rider, and how many orders each has."""
    with transaction() as session:
        rows = session.execute(
            select(
                Restaurant.id,
                Restaurant.name,
                Restaurant.latitude,
                Restaurant.longitude,
                func.count(),
            )
            .join(Order, Order.restaurant_id == Restaurant.id)
            .join(DispatchSession, DispatchSession.order_id == Order.id)
            .where(DispatchSession.status.in_(("SEARCHING", "EXHAUSTED")), Order.status == "READY")
            .group_by(Restaurant.id)
        ).all()
    return [(row[0], row[1], Point(row[2], row[3]), row[4]) for row in rows]


def _free_slots(rider_ids: list[uuid.UUID]) -> int:
    if not rider_ids:
        return 0
    offered = (
        select(func.count())
        .where(
            DispatchOffer.rider_id == Rider.id,
            DispatchOffer.status == "PENDING",
            DispatchOffer.expires_at > func.clock_timestamp(),
        )
        .scalar_subquery()
    )
    free = func.greatest(Rider.capacity - Rider.active_order_count - offered, 0)
    with transaction() as session:
        total = session.scalar(
            select(func.sum(free)).where(
                Rider.id.in_(rider_ids), Rider.is_enabled, Rider.is_accepting_orders
            )
        )
    return int(total or 0)
