"""The database itself must refuse states that would break a business rule."""

import threading
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.infrastructure.database import transaction
from app.models import (
    Assignment,
    Base,
    DispatchOffer,
    DispatchSession,
    IdempotencyKey,
    Payment,
    Restaurant,
    Rider,
    User,
    WebhookEvent,
)
from tests.integration.conftest import World, new_order

NOW = datetime.now(UTC)
MakeWorld = Callable[..., World]


def offer(order_id: uuid.UUID, rider_id: uuid.UUID, **overrides: object) -> DispatchOffer:
    values: dict[str, object] = {
        "order_id": order_id,
        "rider_id": rider_id,
        "search_round": 1,
        "sequence_no": 1,
        "offered_at": NOW,
        "expires_at": NOW + timedelta(seconds=30),
    }
    return DispatchOffer(**(values | overrides))


def rejected(constraint: str, *rows: Base) -> None:
    with pytest.raises(IntegrityError) as error, transaction() as session:
        for row in rows:
            session.add(row)
            session.flush()
    assert constraint in str(error.value.orig)


def test_invalid_rows_are_rejected(make_world: MakeWorld) -> None:
    w = make_world()
    owner = w.customer_id
    rejected("ck_users_role_valid", User(email="a@example.test", role="CHEF"))
    rejected("ck_users_has_contact", User(role="CUSTOMER"))
    rejected("ck_riders_capacity_positive", Rider(user_id=owner, capacity=0))
    rejected("ck_riders_within_capacity", Rider(user_id=owner, capacity=2, active_order_count=3))
    rejected("ck_riders_within_capacity", Rider(user_id=owner, capacity=2, active_order_count=-1))
    rejected(
        "ck_restaurants_coordinates_valid",
        Restaurant(user_id=owner, name="R", address_text="A", latitude=91, longitude=0),
    )
    rejected("ck_orders_status_valid", new_order(owner, w.restaurant_id, status="LOST"))
    rejected("ck_orders_total_adds_up", new_order(owner, w.restaurant_id, total_minor=1))
    rejected(
        "ck_orders_not_delivered_and_cancelled",
        new_order(owner, w.restaurant_id, delivered_at=NOW, cancelled_at=NOW),
    )
    rejected(
        "ck_idempotency_keys_response_complete",
        IdempotencyKey(customer_id=owner, key="k", request_hash="0" * 64, response_status=201),
    )


def test_email_is_unique_ignoring_case(make_world: MakeWorld) -> None:
    rejected(
        "uq_users_email_lower",
        User(email="Same@example.test", role="CUSTOMER"),
        User(email="same@example.test", role="CUSTOMER"),
    )


def test_one_successful_payment_per_order(make_world: MakeWorld) -> None:
    order_id = make_world().order_ids[0]
    paid = {"order_id": order_id, "provider": "mock", "amount_minor": 1, "status": "SUCCEEDED"}
    rejected("uq_payments_one_success_per_order", Payment(**paid), Payment(**paid))


def test_webhook_event_id_is_unique() -> None:
    event = {
        "event_id": "evt_1",
        "provider": "mock",
        "event_type": "payment.succeeded",
        "payload_hash": "0" * 64,
        "processing_status": "PROCESSED",
    }
    with transaction() as session:
        session.add(WebhookEvent(**event))
    rejected("pk_webhook_events", WebhookEvent(**event))


def test_one_dispatch_session_per_order(make_world: MakeWorld) -> None:
    order_id = make_world().order_ids[0]
    rejected(
        "uq_dispatch_sessions_order_id",
        DispatchSession(order_id=order_id, search_radius_m=3000),
        DispatchSession(order_id=order_id, search_radius_m=3000),
    )


def test_offer_rules(make_world: MakeWorld) -> None:
    w = make_world()
    order_id, (first, second) = w.order_ids[0], w.rider_ids
    rejected(
        "uq_dispatch_offer_one_pending_per_order",
        offer(order_id, first),
        offer(order_id, second, sequence_no=2),
    )
    rejected(
        "uq_dispatch_offer_order_round_rider",
        offer(order_id, first, status="EXPIRED"),
        offer(order_id, first, sequence_no=2),
    )
    rejected("ck_dispatch_offers_expires_after_offered", offer(order_id, first, expires_at=NOW))


def test_rider_can_be_offered_the_order_again_in_a_later_round(make_world: MakeWorld) -> None:
    w = make_world()
    with transaction() as session:
        session.add(offer(w.order_ids[0], w.rider_ids[0], status="EXPIRED"))
        session.flush()
        session.add(offer(w.order_ids[0], w.rider_ids[0], search_round=2, sequence_no=2))


def test_racing_assignments_leave_one_rider_on_the_order(make_world: MakeWorld) -> None:
    """The index alone must hold, even if application locking were missing."""
    w = make_world(riders=8)
    start = threading.Barrier(8)

    def assign(rider_id: uuid.UUID) -> bool:
        start.wait(timeout=10)
        try:
            with transaction() as session:
                session.add(Assignment(order_id=w.order_ids[0], rider_id=rider_id))
        except IntegrityError:
            return False
        return True

    with ThreadPoolExecutor(8) as pool:
        assert sum(pool.map(assign, w.rider_ids)) == 1
    with transaction() as session:
        assert session.scalar(select(func.count()).select_from(Assignment)) == 1
