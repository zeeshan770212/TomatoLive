"""Runs in its own database, because it drops and rebuilds the schema."""

import os
import subprocess
import sys
from collections.abc import Iterator

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import CheckConstraint, Engine, create_engine, inspect, make_url, text

from app.config import get_settings
from app.models import Base
from tests.integration.conftest import ROOT

DATABASE = "tomato_migrations_test"


@pytest.fixture(scope="module")
def engine() -> Iterator[Engine]:
    main = make_url(get_settings().database_url.get_secret_value())
    admin = create_engine(main, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f"DROP DATABASE IF EXISTS {DATABASE} WITH (FORCE)"))
        connection.execute(text(f"CREATE DATABASE {DATABASE}"))
    engine = create_engine(main.set(database=DATABASE))
    yield engine
    engine.dispose()
    with admin.connect() as connection:
        connection.execute(text(f"DROP DATABASE {DATABASE} WITH (FORCE)"))
    admin.dispose()


def alembic(engine: Engine, *args: str) -> None:
    url = engine.url.render_as_string(hide_password=False)
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=ROOT,
        env=os.environ | {"DATABASE_URL": url},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_upgrade_matches_models_and_downgrade_removes_everything(engine: Engine) -> None:
    alembic(engine, "upgrade", "head")
    alembic(engine, "upgrade", "head")  # a second run must be a no-op

    with engine.connect() as connection:
        differences = compare_metadata(MigrationContext.configure(connection), Base.metadata)
        checks = set(
            connection.scalars(
                text(
                    "SELECT conname FROM pg_constraint "
                    "WHERE contype = 'c' AND connamespace = 'public'::regnamespace"
                )
            )
        )
    assert differences == []
    # Alembic does not compare CHECK constraints, so compare their names here.
    expected = {
        constraint.name
        for table in Base.metadata.tables.values()
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint)
    }
    assert expected
    assert checks == expected

    alembic(engine, "downgrade", "base")
    assert inspect(engine).get_table_names() == ["alembic_version"]


def test_concurrent_migration_jobs_are_serialized(engine: Engine) -> None:
    url = engine.url.render_as_string(hide_password=False)
    jobs = [
        subprocess.Popen(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=ROOT,
            env=os.environ | {"DATABASE_URL": url},
            stderr=subprocess.PIPE,
        )
        for _ in range(3)
    ]
    for job in jobs:
        _, stderr = job.communicate(timeout=60)
        assert job.returncode == 0, stderr.decode()
