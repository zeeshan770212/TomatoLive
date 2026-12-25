import asyncio

import pytest

from app.errors import DependencyUnavailableError
from app.modules.tracking.hub import OVERFLOW, RESYNC, Event, Hub, Inbox


def drain(inbox: Inbox) -> list[Event]:
    async def run() -> list[Event]:
        events = []
        while event := await inbox.next(0.01):
            events.append(event)
        return events

    return asyncio.run(run())


def test_only_the_latest_position_waits_but_every_status_does() -> None:
    inbox = Inbox(limit=5)
    for n in range(1000):
        inbox.put(("location", {"n": n}))
    inbox.put(("status", {"n": 1}))
    inbox.put(("status", {"n": 2}))
    assert drain(inbox) == [
        ("status", {"n": 1}),
        ("status", {"n": 2}),
        ("location", {"n": 999}),
    ]


def test_overflow_and_resync_come_first() -> None:
    inbox = Inbox(limit=2)
    for n in range(3):
        inbox.put(("status", {"n": n}))
    assert drain(inbox)[0] == OVERFLOW

    inbox = Inbox(limit=2)
    inbox.put(("status", {"n": 1}))
    inbox.put(("location", {"n": 1}))
    inbox.resync()
    assert drain(inbox) == [RESYNC]


def test_joining_fails_cleanly_when_redis_is_down(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.modules.tracking.hub.JOIN_TIMEOUT_SECONDS", 0.2)

    async def run() -> None:
        hub = Hub("redis://127.0.0.1:1")
        hub.start()
        with pytest.raises(DependencyUnavailableError) as error:
            await hub.join("channel", Inbox(1))
        assert error.value.code == "TRACKING_UNAVAILABLE"
        await hub.stop()

    asyncio.run(run())
