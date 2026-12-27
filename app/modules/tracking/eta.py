"""Approximate delivery time from straight-line distance (Document 05, Section 15).

There is no road or traffic data, so the result is always labelled approximate.
"""

import math
from dataclasses import dataclass
from typing import Literal

from app.config import get_settings

EARTH_RADIUS_KM = 6371.0


@dataclass(frozen=True)
class Point:
    lat: float
    lng: float


@dataclass(frozen=True)
class Estimate:
    seconds: int
    minutes: int
    phase: Literal["TO_PICKUP", "TO_CUSTOMER"]


def distance_km(a: Point, b: Point) -> float:
    """Great-circle distance by the haversine formula."""
    lat1, lat2 = math.radians(a.lat), math.radians(b.lat)
    half_lat = (lat2 - lat1) / 2
    half_lng = math.radians(b.lng - a.lng) / 2
    h = math.sin(half_lat) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(half_lng) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(min(1.0, h)))


def road_minutes(straight_km: float) -> float:
    """Riding time over a straight-line distance."""
    settings = get_settings()
    road_km = straight_km * settings.eta_road_distance_multiplier
    return road_km / settings.eta_default_speed_kmph * 60


def estimate(rider: Point, restaurant: Point, customer: Point, *, picked_up: bool) -> Estimate:
    """Time until delivery. Before pickup that includes the restaurant leg and handling time."""
    settings = get_settings()

    def travel_minutes(start: Point, end: Point) -> float:
        return road_minutes(distance_km(start, end))

    if picked_up:
        total = travel_minutes(rider, customer)
    else:
        total = (
            travel_minutes(rider, restaurant)
            + settings.eta_pickup_handling_minutes
            + travel_minutes(restaurant, customer)
        )
    total = min(total, settings.eta_max_minutes)
    return Estimate(
        seconds=round(total * 60),
        minutes=max(settings.eta_min_minutes, math.ceil(total)),
        phase="TO_CUSTOMER" if picked_up else "TO_PICKUP",
    )
