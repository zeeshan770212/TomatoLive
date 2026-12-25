import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import make_url, text

from app.config import get_settings
from app.infrastructure.database import get_engine, transaction
from app.infrastructure.redis import get_redis
from app.models import Base, Order, Restaurant, Rider, User

ROOT = Path(__file__).parents[2]


@pytest.fixture(scope="session", autouse=True)
def schema() -> None:
    database = make_url(get_settings().database_url.get_secret_value()).database
    assert database and database.endswith("_test"), "refusing to run against a non-test database"
    command.upgrade(Config(ROOT / "alembic.ini"), "head")


@pytest.fixture(autouse=True)
def clean(schema: None) -> Iterator[None]:
    yield
    tables = ", ".join(Base.metadata.tables)
    with get_engine().begin() as connection:
        connection.execute(text(f"TRUNCATE {tables}"))
    get_redis().flushdb()


@dataclass
class World:
    """Committed rows for tests that need separate connections."""

    customer_id: uuid.UUID
    restaurant_id: uuid.UUID
    rider_ids: list[uuid.UUID]
    order_ids: list[uuid.UUID]


def new_order(customer_id: uuid.UUID, restaurant_id: uuid.UUID, **overrides: object) -> Order:
    values: dict[str, object] = {
        "customer_id": customer_id,
        "restaurant_id": restaurant_id,
        "status": "READY",
        "subtotal_minor": 50000,
        "delivery_fee_minor": 0,
        "tax_minor": 0,
        "total_minor": 50000,
        "delivery_address_text": "12 Example Road",
        "delivery_latitude": 17.39,
        "delivery_longitude": 78.49,
    }
    return Order(**(values | overrides))


@pytest.fixture
def make_world() -> Callable[..., World]:
    def build(riders: int = 2, orders: int = 1, capacity: int = 2) -> World:
        def user(role: str) -> User:
            return User(email=f"{uuid.uuid4()}@example.test", role=role)

        with transaction() as session:
            customer, owner = user("CUSTOMER"), user("RESTAURANT")
            rider_users = [user("RIDER") for _ in range(riders)]
            session.add_all([customer, owner, *rider_users])
            session.flush()
            restaurant = Restaurant(
                user_id=owner.id, name="R", address_text="A", latitude=17.385, longitude=78.4867
            )
            rider_rows = [Rider(user_id=u.id, capacity=capacity) for u in rider_users]
            session.add_all([restaurant, *rider_rows])
            session.flush()
            order_rows = [new_order(customer.id, restaurant.id) for _ in range(orders)]
            session.add_all(order_rows)
            session.flush()
            return World(
                customer.id,
                restaurant.id,
                [r.id for r in rider_rows],
                [o.id for o in order_rows],
            )

    return build
