"""When riders will reach a restaurant to collect its finished orders."""

import uuid
from collections import defaultdict
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import aliased

from app.config import get_settings
from app.infrastructure.database import transaction
from app.models import Assignment, Order, Restaurant
from app.modules.locations.store import last_position
from app.modules.tracking.eta import Point, distance_km, road_minutes

AT_THE_DOOR_KM = 0.06


@dataclass(frozen=True)
class Arrival:
    order_id: uuid.UUID
    seconds: int | None  # None while the rider's position is not known
    is_here: bool
    collects_elsewhere_first: bool


def arrivals(restaurant_id: uuid.UUID) -> list[Arrival]:
    mine = aliased(Assignment)
    coming = (
        select(mine.rider_id)
        .join(Order, Order.id == mine.order_id)
        .where(
            Order.restaurant_id == restaurant_id,
            Order.status == "READY",
            mine.status == "ASSIGNED",
        )
    )
    with transaction() as session:
        rows = session.execute(
            select(Assignment.rider_id, Order.id, Restaurant)
            .join(Order, Order.id == Assignment.order_id)
            .join(Restaurant, Restaurant.id == Order.restaurant_id)
            .where(
                Assignment.rider_id.in_(coming),
                Assignment.status == "ASSIGNED",
                Order.status == "READY",
            )
        ).all()
    pickups: dict[uuid.UUID, dict[uuid.UUID, Point]] = defaultdict(dict)
    orders: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    for rider_id, order_id, restaurant in rows:
        pickups[rider_id][restaurant.id] = Point(restaurant.latitude, restaurant.longitude)
        if restaurant.id == restaurant_id:
            orders[rider_id].append(order_id)

    found = []
    for rider_id, order_ids in orders.items():
        seconds, here, elsewhere = _reach(rider_id, restaurant_id, pickups[rider_id])
        found += [Arrival(order_id, seconds, here, elsewhere) for order_id in order_ids]
    return found


def _reach(
    rider_id: uuid.UUID, restaurant_id: uuid.UUID, stops: dict[uuid.UUID, Point]
) -> tuple[int | None, bool, bool]:
    """Follows the order in which the rider app sends riders: the nearest pickup first."""
    position = last_position(rider_id)
    if position is None or position.is_stale:
        return None, False, False
    at = Point(position.lat, position.lng)
    if distance_km(at, stops[restaurant_id]) <= AT_THE_DOOR_KM:
        return 0, True, False
    minutes = 0.0
    left = dict(stops)
    while True:
        stop = min(left, key=lambda s: distance_km(at, left[s]))
        minutes += road_minutes(distance_km(at, left[stop]))
        if stop == restaurant_id:
            return round(minutes * 60), False, len(left) < len(stops)
        minutes += get_settings().eta_pickup_handling_minutes
        at = left.pop(stop)
