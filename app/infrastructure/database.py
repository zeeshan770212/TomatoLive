"""PostgreSQL engine, sessions, and transaction boundaries.

Services own transactions; repositories never commit. Use `transaction()` for a unit of
work, or `run_in_transaction()` where a deadlock should replay the whole unit.
"""

import random
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import lru_cache

from psycopg.errors import DeadlockDetected, SerializationFailure
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings


@lru_cache
def get_engine() -> Engine:
    """Created on first use, so importing the app opens no connections."""
    settings = get_settings()
    return create_engine(
        settings.database_url.get_secret_value(),
        pool_size=settings.database_pool_size,
        max_overflow=settings.database_max_overflow,
        pool_timeout=10,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 3},
    )


@lru_cache
def _session_factory() -> sessionmaker[Session]:
    return sessionmaker(get_engine(), expire_on_commit=False)


@contextmanager
def transaction() -> Iterator[Session]:
    """Commit on success, roll back on error, always close."""
    with _session_factory().begin() as session:
        yield session


def get_session() -> Iterator[Session]:
    """Request-scoped session. Anything the service did not commit is rolled back."""
    with _session_factory()() as session:
        yield session


def run_in_transaction[T](work: Callable[[Session], T], attempts: int = 3) -> T:
    """Run `work` in one transaction, replaying it on deadlock or serialization failure.

    `work` may run more than once, so it must have no effects outside the database.
    """
    for attempt in range(1, attempts + 1):
        try:
            with transaction() as session:
                return work(session)
        except DBAPIError as exc:
            retryable = isinstance(exc.orig, DeadlockDetected | SerializationFailure)
            if not retryable or attempt == attempts:
                raise
            time.sleep(random.uniform(0.01, 0.05) * attempt)
    raise AssertionError("unreachable")


def check_database() -> None:
    with get_engine().connect() as connection:
        connection.execute(text("SET LOCAL statement_timeout = '2s'"))
        connection.execute(text("SELECT 1"))
