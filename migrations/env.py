from alembic import context
from sqlalchemy import create_engine, pool, text

from app.config import get_settings
from app.models import Base
from app.observability import configure_logging

settings = get_settings()
MIGRATION_LOCK_ID = 7_406_001


def run_online() -> None:
    engine = create_engine(settings.database_url.get_secret_value(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        # Two deployment jobs must not migrate at once; the second waits, then finds no work.
        # The lock belongs to the connection, so closing it releases the lock.
        connection.execute(text("SELECT pg_advisory_lock(:id)"), {"id": MIGRATION_LOCK_ID})
        connection.commit()
        context.configure(connection=connection, target_metadata=Base.metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    raise SystemExit("Offline mode is not supported; run against a database.")

configure_logging("migrate", settings.log_level)
run_online()
