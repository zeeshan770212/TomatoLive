import threading
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, OperationalError

from app.infrastructure.database import get_session, run_in_transaction, transaction
from app.infrastructure.locks import LockOrderError, RowLocks
from app.infrastructure.redis import WORKER_HEARTBEAT, get_redis
from app.main import app
from app.models import Rider, User
from app.workers.tasks import heartbeat
from tests.integration.conftest import World

MakeWorld = Callable[..., World]


def test_ready_when_dependencies_are_up() -> None:
    response = TestClient(app).get("/health/ready")
    assert response.status_code == 200
    assert response.json()["checks"] == {"database": "ok", "redis": "ok"}


def test_heartbeat_task_records_an_expiring_key() -> None:
    heartbeat()
    assert 0 < get_redis().ttl(WORKER_HEARTBEAT) <= 45


def test_failed_transaction_leaves_nothing_behind() -> None:
    with pytest.raises(RuntimeError), transaction() as session:
        session.add(User(email="gone@example.test", role="CUSTOMER"))
        session.flush()
        raise RuntimeError
    with transaction() as session:
        assert session.scalar(select(User)) is None


def test_request_session_discards_uncommitted_work() -> None:
    request = get_session()
    session = next(request)
    session.add(User(email="gone@example.test", role="CUSTOMER"))
    session.flush()
    request.close()
    with transaction() as check:
        assert check.scalar(select(User)) is None


def test_deadlock_is_replayed_until_both_units_finish(make_world: MakeWorld) -> None:
    first, second = make_world(riders=2, capacity=5).rider_ids
    both_hold_one = threading.Barrier(2)
    attempts = 0

    def add_to(order: tuple[uuid.UUID, uuid.UUID]) -> None:
        waited = False

        def work(session: object) -> None:
            nonlocal waited, attempts
            attempts += 1
            for rider_id in order:
                rider = session.scalar(  # type: ignore[attr-defined]
                    select(Rider).where(Rider.id == rider_id).with_for_update()
                )
                rider.active_order_count += 1
                session.flush()  # type: ignore[attr-defined]
                if not waited:
                    waited = True
                    both_hold_one.wait(timeout=10)

        run_in_transaction(work)

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(add_to, [(first, second), (second, first)]))

    assert attempts == 3  # one side was chosen as the deadlock victim and ran again
    with transaction() as session:
        assert set(session.scalars(select(Rider.active_order_count))) == {2}


def test_business_errors_are_not_replayed(make_world: MakeWorld) -> None:
    calls = 0

    def work(session: object) -> None:
        nonlocal calls
        calls += 1
        session.execute(text("INSERT INTO users (role) VALUES ('CUSTOMER')"))  # type: ignore[attr-defined]

    with pytest.raises(IntegrityError):
        run_in_transaction(work)
    assert calls == 1


def test_locks_out_of_order_are_refused(make_world: MakeWorld) -> None:
    w = make_world()
    with transaction() as session:
        locks = RowLocks(session)
        assert locks.order(w.order_ids[0]) is not None
        assert locks.dispatch_session(w.order_ids[0]) is None
        assert locks.active_assignment(w.order_ids[0]) is None
        assert [r.id for r in locks.riders(reversed(w.rider_ids))] == sorted(w.rider_ids)
        with pytest.raises(LockOrderError):
            locks.order(w.order_ids[0])
        with pytest.raises(LockOrderError):
            locks.rider(w.rider_ids[0])


def test_lock_blocks_others_and_refreshes_stale_rows(make_world: MakeWorld) -> None:
    rider_id = make_world().rider_ids[0]
    with transaction() as session:
        stale = session.get(Rider, rider_id)
        assert stale is not None
        with transaction() as other:
            other.execute(text("UPDATE riders SET active_order_count = 1"))
        assert stale.active_order_count == 0
        locked = RowLocks(session).rider(rider_id)
        assert locked is stale
        assert locked.active_order_count == 1

        with pytest.raises(OperationalError), transaction() as other:
            other.execute(text("SET LOCAL lock_timeout = '100ms'"))
            RowLocks(other).rider(rider_id)
