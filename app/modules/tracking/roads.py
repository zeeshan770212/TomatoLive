"""Routes along real roads, from any server that speaks the OSRM protocol.

Only drawing depends on it. Without a server, or while it fails, routes are straight lines;
orders, dispatch, and the ETA never wait for it.
"""

import json
import logging
import time
from contextlib import suppress
from dataclasses import asdict, dataclass, replace
from functools import lru_cache
from typing import Any, Literal

import httpx
from redis.exceptions import RedisError

from app.config import get_settings
from app.infrastructure.redis import get_redis, road_key
from app.modules.tracking.eta import Point, distance_km

logger = logging.getLogger(__name__)

_KEEP_SECONDS = 24 * 3600
_PAUSE_SECONDS = 30
_paused_until = 0.0  # so that a failing server does not slow every map


Turn = Literal[
    "STRAIGHT",
    "SLIGHT_LEFT",
    "LEFT",
    "SHARP_LEFT",
    "SLIGHT_RIGHT",
    "RIGHT",
    "SHARP_RIGHT",
    "UTURN",
    "ROUNDABOUT",
]
_TURNS: dict[str, Turn] = {
    "straight": "STRAIGHT",
    "slight left": "SLIGHT_LEFT",
    "left": "LEFT",
    "sharp left": "SHARP_LEFT",
    "slight right": "SLIGHT_RIGHT",
    "right": "RIGHT",
    "sharp right": "SHARP_RIGHT",
    "uturn": "UTURN",
}


@dataclass(frozen=True)
class RoadTurn:
    at: int  # index in the leg's points
    turn: Turn
    road: str | None
    exit: int | None


@dataclass(frozen=True)
class Leg:
    points: list[tuple[float, float]]
    distance_m: int
    by_road: bool
    turns: list[RoadTurn]


@lru_cache
def get_client() -> httpx.Client:
    return httpx.Client(timeout=2, headers={"User-Agent": "tomato-live"})


def leg(start: Point, end: Point) -> Leg:
    ends = [(start.lat, start.lng), (end.lat, end.lng)]
    if found := _by_road(start, end):
        points, metres, turns = found
        # The road may begin a few metres from the door.
        moved = [replace(turn, at=turn.at + 1) for turn in turns]
        return Leg([ends[0], *points, ends[1]], round(metres), True, moved)
    return Leg(ends, round(distance_km(start, end) * 1000), False, [])


Road = tuple[list[tuple[float, float]], float, list[RoadTurn]]


def _by_road(start: Point, end: Point) -> Road | None:
    global _paused_until
    base = get_settings().routing_url
    if base == "off" or time.monotonic() < _paused_until:
        return None
    # Four decimals are 11 metres: exact enough to draw, and nearby requests share an answer.
    path = ";".join(f"{p.lng:.4f},{p.lat:.4f}" for p in (start, end))
    try:
        if kept := get_redis().get(road_key(path)):
            points, metres, turns = json.loads(str(kept))
            return [(lat, lng) for lat, lng in points], metres, [RoadTurn(**t) for t in turns]
    except RedisError:
        return None  # without the cache, every map would ask the server
    try:
        reply = get_client().get(
            f"{base.rstrip('/')}/route/v1/driving/{path}",
            params={"overview": "full", "geometries": "geojson", "steps": "true"},
        )
        if reply.status_code == 400:
            return None  # no road joins these two places; the server itself is fine
        reply.raise_for_status()
        route = reply.json()["routes"][0]
        points = [(float(lat), float(lng)) for lng, lat in route["geometry"]["coordinates"]]
        metres = float(route["distance"])
        turns = _turns(route["legs"][0]["steps"])
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as error:
        _paused_until = time.monotonic() + _PAUSE_SECONDS
        logger.warning("routing.unavailable", extra={"error_type": type(error).__name__})
        return None
    with suppress(RedisError):
        kept = json.dumps([points, metres, [asdict(t) for t in turns]])
        get_redis().set(road_key(path), kept, ex=_KEEP_SECONDS)
    return points, metres, turns


def _turns(steps: list[dict[str, Any]]) -> list[RoadTurn]:
    """The steps where a rider has something to do."""
    turns = []
    at = 0
    for step in steps:
        does = step["maneuver"]
        kind, way = does["type"], _TURNS.get(does.get("modifier", ""))
        road = step.get("name") or None
        if kind in ("roundabout", "rotary"):
            turns.append(RoadTurn(at, "ROUNDABOUT", road, does.get("exit")))
        elif kind in ("exit roundabout", "exit rotary"):
            # The road one leaves by is named only here.
            if turns and turns[-1].turn == "ROUNDABOUT":
                turns[-1] = replace(turns[-1], road=road)
        elif (
            way
            and kind not in ("depart", "arrive", "notification")
            # Going straight is worth saying only where the road splits or ends.
            and (way != "STRAIGHT" or kind in ("fork", "end of road"))
        ):
            turns.append(RoadTurn(at, way, road, None))
        # Each step's line starts where the one before it ends.
        at += len(step["geometry"]["coordinates"]) - 1
    return turns
