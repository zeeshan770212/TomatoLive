import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import redis
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import URL, create_engine, make_url, text

from app.config import get_settings
from app.infrastructure.database import get_engine, transaction
from app.infrastructure.redis import get_redis
from app.main import create_app
from app.models import Assignment, Base, Order, Restaurant, Rider, User
from app.modules.auth.security import create_token
from tests.helpers import Api

ROOT = Path(__file__).parents[2]


def recreate_database(name: str) -> URL:
    url = make_url(get_settings().database_url.get_secret_value()).set(database=name)
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
        connection.execute(text(f"CREATE DATABASE {name}"))
    admin.dispose()
    return url


@pytest.fixture(scope="session", autouse=True)
def schema() -> None:
    url = make_url(get_settings().database_url.get_secret_value())
    assert url.database and url.database.endswith("_test"), "not a test database"
    recreate_database(url.database)
    command.upgrade(Config(ROOT / "alembic.ini"), "head")


@pytest.fixture(autouse=True)
def clean(schema: None) -> Iterator[None]:
    yield
    tables = ", ".join(Base.metadata.tables)
    with get_engine().begin() as connection:
        connection.execute(text(f"TRUNCATE {tables}"))
    get_redis().flushdb()
    broker().flushdb()


def broker() -> redis.Redis:
    return redis.Redis.from_url(get_settings().celery_broker_url.get_secret_value())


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
                user_id=owner.id,
                name="R",
                address_text="A",
                latitude=17.385,
                longitude=78.4867,
                approval_status="APPROVED",
                is_active=True,
            )
            rider_rows = [
                Rider(user_id=u.id, capacity=capacity, approval_status="APPROVED", is_enabled=True)
                for u in rider_users
            ]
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


@pytest.fixture
def api() -> Iterator[Api]:
    # HTTPS, because the session cookie is only sent over a secure connection.
    with TestClient(create_app(), base_url="https://testserver") as client:
        yield Api(client)


@pytest.fixture(autouse=True)
def inbox(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str]]:
    """Every email sent during the test: recipient, subject, body."""
    sent: list[tuple[str, str, str]] = []

    def keep(to: str, subject: str, body: str) -> None:
        sent.append((to, subject, body))

    monkeypatch.setattr("app.modules.auth.router.send_email", keep)
    monkeypatch.setattr("app.modules.staff.router.send_email", keep)
    return sent


@dataclass
class Shop:
    """One order's worth of actors, plus an unrelated second set."""

    api: Api
    customer: dict[str, Any]
    restaurant: dict[str, Any]
    rider: dict[str, Any]
    other_customer: dict[str, Any]
    other_restaurant: dict[str, Any]
    other_rider: dict[str, Any]
    admin: dict[str, Any]

    def order(self) -> dict[str, Any]:
        response = self.api.order(self.customer, {"restaurant_id": self.restaurant["id"]})
        assert response.status_code == 201, response.text
        order: dict[str, Any] = response.json()
        return order

    def order_at(self, status: str) -> dict[str, Any]:
        """Move a paid order forward to `status` through the API."""
        order = self.order()
        assert self.api.pay(order).json()["processed"] is True
        steps = {
            "ACCEPTED": self.restaurant,
            "READY": self.restaurant,
            "PICKED_UP": self.rider,
            "DELIVERED": self.rider,
        }
        if status == "PLACED":
            return order
        for step, actor in steps.items():
            if step == "PICKED_UP":
                self.assign(order["id"])
            response = self.api.status(actor, order["id"], step)
            assert response.status_code == 200, response.text
            if step == status:
                break
        return order

    def assign(self, order_id: str) -> None:
        """What an accepted offer leaves behind, for tests that are not about dispatch."""
        rider_id = uuid.UUID(self.rider["id"])
        with transaction() as session:
            session.add(Assignment(order_id=uuid.UUID(order_id), rider_id=rider_id))
            session.get_one(Rider, rider_id).active_order_count += 1


@pytest.fixture
def shop(api: Api) -> Shop:
    actors = api.actors(riders=2, restaurants=2, customers=2)
    with transaction() as session:
        admin = User(email="admin@example.test", role="ADMIN", staff_role="SUPER_ADMIN")
        session.add(admin)
        session.flush()
        token = create_token(admin.id, "ADMIN", timedelta(minutes=5))
    return Shop(
        api,
        *(actors[kind][0] for kind in ("customers", "restaurants", "riders")),
        *(actors[kind][1] for kind in ("customers", "restaurants", "riders")),
        admin={"id": str(admin.id), "token": token},
    )
