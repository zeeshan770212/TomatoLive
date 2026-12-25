"""Rider positions in Redis (Document 05, Section 5). Only the latest one is kept."""

import uuid
from collections.abc import Iterable
from dataclasses import dataclass

from app.config import get_settings
from app.infrastructure.redis import RIDERS_GEO, RIDERS_LAST_SEEN, get_redis, rider_location_key


@dataclass(frozen=True)
class Position:
    rider_id: uuid.UUID
    lat: float
    lng: float


def mark_online(positions: Iterable[Position]) -> None:
    """Store positions as if each rider had just sent a ping."""
    redis = get_redis()
    seconds, micros = redis.time()
    now_ms = seconds * 1000 + micros // 1000
    ttl = get_settings().rider_location_metadata_ttl_seconds
    with redis.pipeline(transaction=True) as pipe:
        for p in positions:
            member, key = str(p.rider_id), rider_location_key(p.rider_id)
            pipe.geoadd(RIDERS_GEO, (p.lng, p.lat, member))
            pipe.zadd(RIDERS_LAST_SEEN, {member: now_ms})
            pipe.hset(key, mapping={"lat": p.lat, "lng": p.lng, "received_at_ms": now_ms})
            pipe.expire(key, ttl)
        pipe.execute()
