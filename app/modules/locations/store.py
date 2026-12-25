"""Rider positions in Redis (Document 05, Sections 6 to 10). Only the latest one is kept.

Each operation is one Lua script, so the GEO index, last-seen score, and metadata always
change together, and every age is measured by the Redis clock.
"""

import logging
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime

from redis.client import Pipeline
from redis.commands.core import Script

from app.config import get_settings
from app.infrastructure.redis import (
    RIDERS_GEO,
    RIDERS_LAST_SEEN,
    get_redis,
    rider_channel,
    rider_location_key,
)

logger = logging.getLogger(__name__)

SWEEP_BATCH = 500

_NOW = """
local time = redis.call('TIME')
local now = time[1] * 1000 + math.floor(time[2] / 1000)
local function ms(value) return string.format('%.0f', value) end
"""

# Returns {accepted, received_at_ms}.
_RECORD = (
    _NOW
    + """
local member, lat, lng, sequence = ARGV[1], ARGV[2], ARGV[3], ARGV[4]
local ttl, online_ms, channel, low_accuracy = ARGV[5], tonumber(ARGV[6]), ARGV[7], ARGV[8]

if sequence ~= '' then
  local last = redis.call('HMGET', KEYS[3], 'sequence', 'received_at_ms')
  -- After an offline gap any sequence is accepted, so a restarted app is not locked out.
  if last[1] and now - tonumber(last[2]) <= online_ms
      and tonumber(sequence) <= tonumber(last[1]) then
    return {0, last[2]}
  end
end

redis.call('GEOADD', KEYS[1], lng, lat, member)
redis.call('ZADD', KEYS[2], ms(now), member)
redis.call('DEL', KEYS[3])
redis.call('HSET', KEYS[3], 'lat', lat, 'lng', lng, 'received_at_ms', ms(now),
  unpack(ARGV, 9))
redis.call('EXPIRE', KEYS[3], ttl)
redis.call('PUBLISH', channel, '{"event":"location","data":{"rider_id":"' .. member ..
  '","lat":' .. lat .. ',"lng":' .. lng .. ',"observed_at_ms":' .. ms(now) ..
  ',"low_accuracy":' .. low_accuracy .. '}}')
return {1, ms(now)}
"""
)

# Reads the score and removes the member in one step, so a ping can never be undone by a
# sweep that saw the older score.
_SWEEP = (
    _NOW
    + """
local stale = redis.call('ZRANGEBYSCORE', KEYS[2], '-inf', '(' .. ms(now - tonumber(ARGV[1])),
  'WITHSCORES', 'LIMIT', 0, ARGV[2])
for i = 1, #stale, 2 do
  redis.call('ZREM', KEYS[1], stale[i])
  redis.call('ZREM', KEYS[2], stale[i])
  redis.call('PUBLISH', ARGV[3] .. stale[i], '{"event":"location_stale","data":{"rider_id":"' ..
    stale[i] .. '","last_observed_at_ms":' .. ms(tonumber(stale[i + 1])) .. '}}')
end
return #stale / 2
"""
)

# Returns {member, distance, member, distance, ...}, nearest first.
_NEARBY = (
    _NOW
    + """
local limit = tonumber(ARGV[5])
local function search(count)
  local args = {KEYS[1], 'FROMLONLAT', ARGV[2], ARGV[1], 'BYRADIUS', ARGV[3], 'm', 'ASC'}
  if count then
    args[#args + 1] = 'COUNT'
    args[#args + 1] = count
  end
  args[#args + 1] = 'WITHDIST'
  local found, online = redis.call('GEOSEARCH', unpack(args)), {}
  for _, hit in ipairs(found) do
    local seen = redis.call('ZSCORE', KEYS[2], hit[1])
    if seen and now - tonumber(seen) <= tonumber(ARGV[4]) and #online < limit * 2 then
      online[#online + 1] = hit[1]
      online[#online + 1] = hit[2]
    end
  end
  return online, #found
end
local online, found = search(limit)
-- Riders not yet swept may have used up the limit; look past them.
if #online < limit * 2 and found == limit then online = search(nil) end
return online
"""
)


@dataclass(frozen=True)
class Position:
    rider_id: uuid.UUID
    lat: float
    lng: float
    accuracy_m: float | None = None
    sequence: int | None = None
    # Diagnostics that are stored but never used for decisions.
    extra: dict[str, float | str] = field(default_factory=dict)


@dataclass(frozen=True)
class Receipt:
    accepted: bool
    received_at: datetime


@dataclass(frozen=True)
class NearbyRider:
    rider_id: uuid.UUID
    distance_m: int


def record_ping(position: Position) -> Receipt:
    """Store and announce a position. Not accepted if a newer sequence is already stored."""
    accepted, received_at_ms = _record(position, get_redis().register_script(_RECORD))
    return Receipt(bool(accepted), datetime.fromtimestamp(int(received_at_ms) / 1000, UTC))


def mark_online(positions: Iterable[Position]) -> None:
    """Record many positions in one round trip, as if each rider had just sent a ping."""
    script = get_redis().register_script(_RECORD)
    with get_redis().pipeline(transaction=False) as pipe:
        for position in positions:
            _record(position, script, pipe)
        pipe.execute()


def remove_offline() -> int:
    """Take silent riders out of the search index. Their orders and capacity are untouched."""
    script = get_redis().register_script(_SWEEP)
    offline_ms = get_settings().rider_offline_seconds * 1000
    total, removed = 0, SWEEP_BATCH
    while removed == SWEEP_BATCH:
        removed = script(
            keys=[RIDERS_GEO, RIDERS_LAST_SEEN], args=[offline_ms, SWEEP_BATCH, rider_channel("")]
        )
        total += removed
    if total:
        logger.info("rider.offline_detected", extra={"count": total})
    return total


def nearby_online(lat: float, lng: float, radius_m: int, limit: int) -> list[NearbyRider]:
    """Riders inside the radius who pinged recently, nearest first.

    Freshness is checked here, not left to the sweeper, so a late sweep cannot offer an order
    to an offline rider.
    """
    offline_ms = get_settings().rider_offline_seconds * 1000
    flat = get_redis().register_script(_NEARBY)(
        keys=[RIDERS_GEO, RIDERS_LAST_SEEN], args=[lat, lng, radius_m, offline_ms, limit]
    )
    return [
        NearbyRider(uuid.UUID(member), round(float(distance)))
        for member, distance in zip(flat[::2], flat[1::2], strict=True)
    ]


@dataclass(frozen=True)
class LastPosition:
    lat: float
    lng: float
    received_at_ms: int
    is_stale: bool
    low_accuracy: bool

    def as_stale(self) -> "LastPosition":
        return replace(self, is_stale=True)


def last_position(rider_id: object) -> LastPosition | None:
    """Where the rider was last seen, or None if that was too long ago to be kept."""
    settings = get_settings()
    with get_redis().pipeline(transaction=False) as pipe:
        pipe.hgetall(rider_location_key(rider_id))
        pipe.time()
        stored, (seconds, micros) = pipe.execute()
    if not stored:
        return None
    received_at_ms = int(stored["received_at_ms"])
    age_ms = seconds * 1000 + micros // 1000 - received_at_ms
    return LastPosition(
        lat=float(stored["lat"]),
        lng=float(stored["lng"]),
        received_at_ms=received_at_ms,
        is_stale=age_ms > settings.rider_offline_seconds * 1000,
        low_accuracy=float(stored.get("accuracy_m", 0))
        > settings.rider_location_max_accuracy_meters,
    )


def online_positions() -> dict[str, tuple[float, float]]:
    """(lat, lng) of every rider who pinged recently, by rider ID."""
    client = get_redis()
    seconds, _ = client.time()
    oldest = (seconds - get_settings().rider_offline_seconds) * 1000
    members = [str(m) for m in client.zrangebyscore(RIDERS_LAST_SEEN, oldest, "+inf")]
    if not members:
        return {}
    points = client.geopos(RIDERS_GEO, *members)
    return {m: (p[1], p[0]) for m, p in zip(members, points, strict=True) if p}


def _record(position: Position, script: Script, pipe: Pipeline | None = None) -> list[str]:
    settings = get_settings()
    accuracy = position.accuracy_m
    low_accuracy = accuracy is not None and accuracy > settings.rider_location_max_accuracy_meters
    details: dict[str, float | str] = {**position.extra}
    if accuracy is not None:
        details["accuracy_m"] = accuracy
    if position.sequence is not None:
        details["sequence"] = position.sequence
    result: list[str] = script(
        keys=[RIDERS_GEO, RIDERS_LAST_SEEN, rider_location_key(position.rider_id)],
        args=[
            str(position.rider_id),
            position.lat,
            position.lng,
            "" if position.sequence is None else position.sequence,
            settings.rider_location_metadata_ttl_seconds,
            settings.rider_offline_seconds * 1000,
            rider_channel(position.rider_id),
            "true" if low_accuracy else "false",
            *(part for pair in details.items() for part in pair),
        ],
        client=pipe,
    )
    return result
