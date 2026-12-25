import json
import logging
import threading
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

import pytest
from celery.contrib.testing.worker import start_worker
from kombu.exceptions import OperationalError as BrokerError
from sqlalchemy import func, select, update

from app.api import metrics
from app.infrastructure.database import transaction
from app.infrastructure.outbox import enqueue_order_event
from app.infrastructure.redis import get_redis, order_channel
from app.models import OutboxEvent
from app.modules.dispatch.engine import Outcome
from app.workers import publisher, tasks
from app.workers.celery_app import celery_app
from app.workers.publisher import publish_pending
from tests.integration.conftest import Shop, broker


def add_events(count: int, event_type: str = "ORDER_READY") -> None:
    with transaction() as session:
        for _ in range(count):
            enqueue_order_event(session, uuid.uuid4(), event_type)


def events() -> list[OutboxEvent]:
    with transaction() as session:
        return list(session.scalars(select(OutboxEvent).order_by(OutboxEvent.created_at)))


def queued() -> list[dict[str, Any]]:
    """Decoded headers and arguments of the messages waiting in the dispatch queue."""
    messages = [json.loads(m) for m in broker().lrange("dispatch", 0, -1)]
    return [m["headers"] for m in messages]


def make_due() -> None:
    with transaction() as session:
        session.execute(update(OutboxEvent).values(available_at=func.now()))


@pytest.fixture
def broken(monkeypatch: pytest.MonkeyPatch) -> Iterator[pytest.MonkeyPatch]:
    def refuse(*_: Any, **__: Any) -> None:
        raise BrokerError("redis://:hunter2@internal refused")

    with monkeypatch.context() as patch:
        patch.setattr(celery_app, "send_task", refuse)
        yield patch


def test_ready_order_becomes_a_dispatch_job(shop: Shop) -> None:
    order_id = shop.order_at("READY")["id"]
    assert publish_pending() == 4  # created, paid, accepted, ready
    assert publish_pending() == 0
    (job,) = queued()
    ready = next(e for e in events() if e.event_type == "ORDER_READY")
    assert (job["task"], job["id"]) == ("dispatch.order", str(ready.id))
    assert order_id in job["kwargsrepr"]
    assert all(e.published_at and e.attempts == 1 and e.locked_by is None for e in events())


def test_rolled_back_work_publishes_nothing() -> None:
    with pytest.raises(RuntimeError), transaction() as session:
        enqueue_order_event(session, uuid.uuid4(), "ORDER_READY")
        session.flush()
        raise RuntimeError
    assert publish_pending() == 0
    assert queued() == []


def test_backlogs_larger_than_a_batch_are_drained() -> None:
    add_events(230)
    assert publish_pending() == 230
    assert len(queued()) == 230


def test_concurrent_publishers_do_not_repeat_each_other() -> None:
    add_events(300)
    with ThreadPoolExecutor(6) as pool:
        totals = list(pool.map(lambda _: publish_pending(), range(6)))
    assert sum(totals) == 300
    ids = [job["id"] for job in queued()]
    assert len(ids) == len(set(ids)) == 300


def test_broker_outage_keeps_events_and_recovers(
    broken: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    add_events(5)
    assert publish_pending() == 0
    # The first failure stops the run, so an outage does not mean five timeouts.
    assert [e.attempts for e in events()].count(1) == 1
    assert [e.attempts for e in events()].count(0) == 4
    assert {e.last_error for e in events()} == {"OperationalError", None}
    assert all(e.locked_by is None and e.published_at is None for e in events())
    assert "hunter2" not in caplog.text

    broken.undo()
    make_due()
    assert publish_pending() == 5
    assert all(e.published_at and e.last_error is None for e in events())


def test_failures_back_off_but_are_never_dropped(broken: pytest.MonkeyPatch) -> None:
    add_events(1)
    delays = []
    for _ in range(8):
        make_due()
        publish_pending()
        with transaction() as session:
            delay = OutboxEvent.available_at - func.clock_timestamp()
            delays.append(round(session.scalars(select(func.extract("epoch", delay))).one()))
        assert publish_pending() == 0  # not due yet
    assert delays == [1, 2, 4, 8, 16, 32, 60, 60]
    assert events()[0].attempts == 8
    assert events()[0].published_at is None


def test_one_bad_event_does_not_block_the_rest() -> None:
    add_events(3)
    with transaction() as session:
        bad = session.scalars(select(OutboxEvent).order_by(OutboxEvent.created_at)).first()
        assert bad is not None
        bad.payload = {}
    assert publish_pending() == 2
    assert [e.last_error for e in events()] == ["KeyError", None, None]


def test_crash_after_sending_causes_a_repeat_not_a_loss(monkeypatch: pytest.MonkeyPatch) -> None:
    add_events(1)

    def crash(*_: Any) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(publisher, "_record", crash)
        with pytest.raises(KeyboardInterrupt):
            publish_pending()
    assert publish_pending() == 0  # still leased to the crashed publisher
    with transaction() as session:
        session.execute(
            update(OutboxEvent).values(
                locked_at=func.now() - publisher.LEASE - timedelta(seconds=1)
            )
        )
    assert publish_pending() == 1
    first, second = queued()
    assert first["id"] == second["id"]  # consumers can recognise the repeat


def test_retries_and_assignments_are_published(shop: Shop) -> None:
    order_id, rider_id = uuid.uuid4(), str(uuid.uuid4())
    with get_redis().pubsub(ignore_subscribe_messages=True) as listener:
        listener.subscribe(order_channel(order_id))
        listener.get_message(timeout=1)
        with transaction() as session:
            enqueue_order_event(session, order_id, "DISPATCH_RETRY")
            enqueue_order_event(session, order_id, "RIDER_ASSIGNED", rider_id=rider_id)
        assert publish_pending() == 2
        message = listener.get_message(timeout=1)
    assert [job["task"] for job in queued()] == ["dispatch.order"]
    assert message is not None
    content = json.loads(message["data"])
    assert (content["event"], content["data"]["rider_id"]) == ("assignment", rider_id)


def test_status_changes_reach_subscribers(shop: Shop) -> None:
    order = shop.order_at("ACCEPTED")
    with get_redis().pubsub(ignore_subscribe_messages=True) as listener:
        listener.subscribe(order_channel(order["id"]))
        listener.get_message(timeout=1)
        publish_pending()
        message = listener.get_message(timeout=1)
        assert listener.get_message(timeout=0.2) is None
    assert message is not None
    content = json.loads(message["data"])
    assert (content["event"], content["data"]["status"]) == ("status", "ACCEPTED")


def test_refunds_are_flagged_for_operations(shop: Shop, caplog: pytest.LogCaptureFixture) -> None:
    order_id = shop.order_at("ACCEPTED")["id"]
    shop.api.status(shop.restaurant, order_id, "CANCELLED")
    logging.getLogger("app.workers.publisher").addHandler(caplog.handler)
    publish_pending()
    logging.getLogger("app.workers.publisher").removeHandler(caplog.handler)
    assert "operations.refund_required" in caplog.text


def test_metrics_show_the_backlog(shop: Shop, broken: pytest.MonkeyPatch) -> None:
    add_events(3)
    publish_pending()
    broker().lpush("dispatch", "x", "y")
    text = shop.api.client.get("/metrics").text
    assert "outbox_pending_events 3.0" in text
    assert "outbox_failing_events 1.0" in text
    assert 'celery_queue_depth{queue="dispatch"} 2.0' in text
    assert "riders_online_current 2.0" in text

    def down() -> None:
        raise metrics.SQLAlchemyError

    broken.setattr(metrics, "transaction", down)
    assert "outbox_pending_events NaN" in shop.api.client.get("/metrics").text


def test_a_real_worker_runs_the_job(shop: Shop, monkeypatch: pytest.MonkeyPatch) -> None:
    order_id = shop.order_at("READY")["id"]
    received: list[uuid.UUID] = []
    done = threading.Event()

    def record(value: uuid.UUID) -> Outcome:
        received.append(value)
        done.set()
        return Outcome.OFFERED

    monkeypatch.setattr(tasks, "dispatch", record)
    publish_pending()
    with start_worker(
        celery_app, pool="solo", queues=["dispatch"], perform_ping_check=False, loglevel="ERROR"
    ):
        assert done.wait(15)
    assert received == [uuid.UUID(order_id)]
    assert queued() == []


def test_schedule_only_names_real_tasks() -> None:
    schedule = celery_app.conf.beat_schedule.values()
    assert {entry["task"] for entry in schedule} <= set(celery_app.tasks)
    assert {"outbox.publish", "locations.sweep", "dispatch.recover"} <= {
        entry["task"] for entry in schedule
    }
