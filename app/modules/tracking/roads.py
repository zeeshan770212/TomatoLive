"""Routes along real roads, from any server that speaks the OSRM protocol.

Only drawing depends on it. Without a server, or while it fails, routes are straight lines;
orders, dispatch, and the ETA never wait for it.
"""

import json
import logging
import time
from contextlib import suppress
from dataclasses import dataclass
from functools import lru_cache

import httpx
from redis.exceptions import RedisError

from app.config import get_settings
from app.infrastructure.redis import get_redis, road_key
from app.modules.tracking.eta import Point, distance_km

logger = logging.getLogger(__name__)

_KEEP_SECONDS = 24 * 3600
_PAUSE_SECONDS = 30
_paused_until = 0.0  # so that a failing server does not slow every map


@dataclass(frozen=True)
class Leg:
    points: list[tuple[float, float]]
    distance_m: int
    by_road: bool


@lru_cache
def get_client() -> httpx.Client:
    return httpx.Client(timeout=2, headers={"User-Agent": "tomato-live"})


def leg(start: Point, end: Point) -> Leg:
    ends = [(start.lat, start.lng), (end.lat, end.lng)]
    if found := _by_road(start, end):
        points, metres = found
        # The road may begin a few metres from the door.
        return Leg([ends[0], *points, ends[1]], round(metres), by_road=True)
    return Leg(ends, round(distance_km(start, end) * 1000), by_road=False)


def _by_road(start: Point, end: Point) -> tuple[list[tuple[float, float]], float] | None:
    global _paused_until
    base = get_settings().routing_url
    if not base or time.monotonic() < _paused_until:
        return None
    # Four decimals are 11 metres: exact enough to draw, and nearby requests share an answer.
    path = ";".join(f"{p.lng:.4f},{p.lat:.4f}" for p in (start, end))
    try:
        if kept := get_redis().get(road_key(path)):
            points, metres = json.loads(str(kept))
            return [(lat, lng) for lat, lng in points], metres
    except RedisError:
        return None  # without the cache, every map would ask the server
    try:
        reply = get_client().get(
            f"{base.rstrip('/')}/route/v1/driving/{path}",
            params={"overview": "full", "geometries": "geojson"},
        )
        if reply.status_code == 400:
            return None  # no road joins these two places; the server itself is fine
        reply.raise_for_status()
        route = reply.json()["routes"][0]
        points = [(float(lat), float(lng)) for lng, lat in route["geometry"]["coordinates"]]
        metres = float(route["distance"])
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as error:
        _paused_until = time.monotonic() + _PAUSE_SECONDS
        logger.warning("routing.unavailable", extra={"error_type": type(error).__name__})
        return None
    with suppress(RedisError):
        get_redis().set(road_key(path), json.dumps([points, metres]), ex=_KEEP_SECONDS)
    return points, metres
