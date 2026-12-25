"""Fans Redis Pub/Sub messages out to the live streams of this process.

All streams share one Redis connection. Pub/Sub keeps nothing for a listener that is away, so
after a lost connection every stream is told to send a fresh snapshot.
"""

import asyncio
import json
import logging
from collections import deque
from contextlib import suppress
from typing import Any

from prometheus_client import Counter
from redis.asyncio import Redis
from redis.asyncio.client import PubSub
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError

from app.errors import DependencyUnavailableError

logger = logging.getLogger(__name__)

RECONNECTS = Counter("tracking_pubsub_reconnects_total", "Pub/Sub connections lost")
DROPPED = Counter("tracking_events_dropped_total", "Events not sent to slow clients", ["reason"])

# Always subscribed, so the connection has something to listen to when nobody is tracking.
KEEPALIVE = "tracking:keepalive"
PING_AFTER_SECONDS = 10
RECONNECT_SECONDS = 1
JOIN_TIMEOUT_SECONDS = 3

Event = tuple[str, dict[str, Any]]
RESYNC: Event = ("resync", {})
OVERFLOW: Event = ("overflow", {})


class Inbox:
    """Events waiting for one stream. Its size is bounded however slowly the client reads."""

    def __init__(self, limit: int) -> None:
        self._limit = limit
        self._events: deque[Event] = deque()
        self._location: Event | None = None
        self._signal: Event | None = None
        self._wake = asyncio.Event()

    def put(self, event: Event) -> None:
        if event[0].startswith("location"):
            # Only the latest position matters, so a newer one replaces it.
            if self._location is not None:
                DROPPED.labels("superseded").inc()
            self._location = event
        elif len(self._events) >= self._limit:
            DROPPED.labels("overflow").inc()
            self._signal = OVERFLOW
        else:
            self._events.append(event)
        self._wake.set()

    def resync(self) -> None:
        """What is waiting may have gaps. The next snapshot covers all of it."""
        self._events.clear()
        self._location = None
        self._signal = RESYNC
        self._wake.set()

    async def next(self, timeout: float) -> Event | None:
        """The next event, or None if nothing arrives in time."""
        with suppress(TimeoutError):
            async with asyncio.timeout(max(timeout, 0)):
                await self._wake.wait()
        event: Event | None = None
        if self._signal:
            event, self._signal = self._signal, None
        elif self._events:
            event = self._events.popleft()
        elif self._location:
            event, self._location = self._location, None
        if not (self._signal or self._events or self._location):
            self._wake.clear()
        return event


class Hub:
    def __init__(self, redis_url: str) -> None:
        self._url = redis_url
        self._members: dict[str, set[Inbox]] = {}
        self._ready: dict[str, asyncio.Event] = {}
        self._requested: set[str] = set()  # on the current connection
        self._pubsub: PubSub | None = None
        self._lock = asyncio.Lock()  # keeps SUBSCRIBE and UNSUBSCRIBE in order
        self._releases: set[asyncio.Task[None]] = set()
        self._task: asyncio.Task[None] | None = None
        self.streams = 0

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task

    async def join(self, channel: str, inbox: Inbox) -> None:
        """Returns once Redis has confirmed that messages will arrive."""
        self._members.setdefault(channel, set()).add(inbox)
        ready = self._ready.setdefault(channel, asyncio.Event())
        try:
            async with asyncio.timeout(JOIN_TIMEOUT_SECONDS):
                async with self._lock:
                    if self._pubsub and channel not in self._requested:
                        self._requested.add(channel)
                        # If this fails the connection is gone, and reconnecting subscribes.
                        with suppress(RedisError, OSError):
                            await self._pubsub.subscribe(channel)
                await ready.wait()
        except TimeoutError:
            raise DependencyUnavailableError(
                "Live tracking is unavailable; retry shortly", code="TRACKING_UNAVAILABLE"
            ) from None

    def leave(self, inbox: Inbox) -> None:
        """Does not wait, so it also works while the stream's own task is being cancelled."""
        for channel, members in list(self._members.items()):
            members.discard(inbox)
            if not members:
                self._release_later(channel)

    def _release_later(self, channel: str) -> None:
        task = asyncio.create_task(self._release(channel))
        self._releases.add(task)
        task.add_done_callback(self._releases.discard)

    async def _release(self, channel: str) -> None:
        async with self._lock:
            ready = self._ready.get(channel)
            # Unconfirmed channels are released on confirmation. Otherwise that confirmation
            # could be mistaken for the answer to a later subscription.
            if self._members.get(channel) or ready is None or not ready.is_set():
                return
            self._members.pop(channel, None)
            del self._ready[channel]
            self._requested.discard(channel)
            if self._pubsub:
                with suppress(RedisError, OSError):
                    await self._pubsub.unsubscribe(channel)

    async def _run(self) -> None:
        while True:
            try:
                await self._listen()
            except (RedisError, OSError) as error:
                logger.warning(
                    "tracking.pubsub_disconnected", extra={"error_type": type(error).__name__}
                )
            except Exception:
                logger.exception("tracking.pubsub_failed")
            self._pubsub = None
            for ready in self._ready.values():
                ready.clear()
            RECONNECTS.inc()
            await asyncio.sleep(RECONNECT_SECONDS)

    async def _listen(self) -> None:
        """Serve one connection until it fails."""
        client = Redis.from_url(
            self._url,
            decode_responses=True,
            socket_connect_timeout=2,
            retry=Retry(NoBackoff(), 0),  # reconnecting is handled here, not by the library
        )
        async with client, client.pubsub() as pubsub:
            async with self._lock:
                self._requested = {KEEPALIVE, *self._members}
                restoring = set(self._requested)
                await pubsub.subscribe(*self._requested)
                self._pubsub = pubsub
            pinged = False
            while True:
                message = await pubsub.get_message(timeout=PING_AFTER_SECONDS)
                if message is None:
                    if pinged:
                        raise ConnectionError("no answer to PING")
                    pinged = True
                    await pubsub.ping()
                    continue
                pinged = False
                if message["type"] == "subscribe":
                    self._confirm(message["channel"])
                    if restoring:
                        restoring.discard(message["channel"])
                        if not restoring:
                            self._resync_all()
                elif message["type"] == "message":
                    content = json.loads(message["data"])
                    for inbox in tuple(self._members.get(message["channel"], ())):
                        inbox.put((content["event"], content["data"]))

    def _confirm(self, channel: str) -> None:
        ready = self._ready.setdefault(channel, asyncio.Event())
        if ready.is_set():
            # Asked for once but confirmed twice: the library reconnected without telling us.
            raise ConnectionError("connection was replaced")
        ready.set()
        if channel != KEEPALIVE and not self._members.get(channel):
            self._release_later(channel)

    def _resync_all(self) -> None:
        for inbox in {inbox for members in self._members.values() for inbox in members}:
            inbox.resync()
