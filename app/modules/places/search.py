"""Real addresses, from any server that speaks the Photon protocol (OpenStreetMap data).

Only filling in an address depends on it. Without it people pick an area or move the map.
"""

import hashlib
import json
import logging
import re
import time
from contextlib import suppress
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import httpx
from redis.exceptions import RedisError

from app.config import get_settings
from app.errors import DependencyUnavailableError
from app.infrastructure.redis import get_redis, place_key

logger = logging.getLogger(__name__)

_KEEP_SECONDS = 24 * 3600
_PAUSE_SECONDS = 15
_paused_until = 0.0  # so that a failing server does not slow every keystroke
_TOO_WIDE = {"country", "state", "county"}


@dataclass(frozen=True)
class Place:
    name: str
    address: str
    lat: float
    lng: float


@lru_cache
def get_client() -> httpx.Client:
    return httpx.Client(timeout=3, headers={"User-Agent": "tomato-live"})


def find(words: str, lat: float, lng: float) -> list[Place]:
    """Places that match, those near the point first."""
    # One decimal is 11 km: enough to prefer this city, without saying where the person is.
    near = {"lat": f"{lat:.1f}", "lon": f"{lng:.1f}"}
    features = _ask("/api", {"q": words, "limit": "8", "lang": "en", **near})
    found: dict[tuple[str, str], Place] = {}
    for feature in features:
        if feature["properties"].get("type") not in _TOO_WIDE and (place := _place(feature)):
            found.setdefault((place.name, place.address), place)
    return list(found.values())[:6]


def at(lat: float, lng: float) -> Place | None:
    """The street and area at a point. Never the business next door, which is not the address."""
    # Four decimals are 11 metres, so that small moves share an answer.
    where = {"lat": f"{lat:.4f}", "lon": f"{lng:.4f}"}
    for feature in _ask("/reverse", {**where, "lang": "en"}):
        about = feature["properties"]
        if about.get("street"):
            about.pop("name", None)
        about.pop("housenumber", None)
        if place := _place(feature):
            return Place(place.name, place.address, lat, lng)
    return None


def _place(feature: dict[str, Any]) -> Place | None:
    about = feature["properties"]
    if about.get("countrycode") != "IN":
        return None
    street = " ".join(filter(None, (about.get("housenumber"), about.get("street"))))
    # OpenStreetMap names Hyderabad's districts after election wards: "Ward 93 Banjara Hills".
    district = re.sub(r"^Ward \d+ ", "", about.get("district") or "")
    parts = [about.get("name"), street, about.get("locality"), district, about.get("city")]
    parts = list(dict.fromkeys(part for part in parts if part))
    if not parts:
        return None
    lng, lat = feature["geometry"]["coordinates"]
    rest = ", ".join(parts[1:] or [about.get("county") or about.get("state") or "India"])
    if about.get("postcode"):
        rest += f" {about['postcode']}"
    return Place(parts[0], rest, float(lat), float(lng))


def _ask(path: str, params: dict[str, str]) -> list[dict[str, Any]]:
    global _paused_until
    base = get_settings().geocoding_url
    if base == "off" or time.monotonic() < _paused_until:
        raise _unavailable()
    # Hashed, because what people search for is where they live.
    asked = json.dumps([path, params], sort_keys=True).lower()
    key = place_key(hashlib.sha256(asked.encode()).hexdigest())
    with suppress(RedisError):
        if kept := get_redis().get(key):
            return list(json.loads(str(kept)))
    try:
        reply = get_client().get(base.rstrip("/") + path, params=params)
        if reply.status_code == 400:
            return []  # it cannot read these words; the server itself is fine
        reply.raise_for_status()
        features = [
            {
                "geometry": {"coordinates": [float(n) for n in f["geometry"]["coordinates"][:2]]},
                "properties": {k: str(v) for k, v in f["properties"].items() if v},
            }
            for f in reply.json()["features"]
        ]
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as error:
        _paused_until = time.monotonic() + _PAUSE_SECONDS
        logger.warning("places.unavailable", extra={"error_type": type(error).__name__})
        raise _unavailable() from error
    with suppress(RedisError):
        get_redis().set(key, json.dumps(features), ex=_KEEP_SECONDS)
    return features


def _unavailable() -> DependencyUnavailableError:
    return DependencyUnavailableError(
        "Address search isn't available right now. Choose an area or move the map instead.",
        code="PLACES_UNAVAILABLE",
    )
