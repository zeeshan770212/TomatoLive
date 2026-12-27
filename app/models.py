"""PostgreSQL schema as ORM models. Document 02 owns the design.

Migrations are the only thing that creates tables; a test fails if they and these models
differ. Statuses are strings with CHECK constraints rather than enum types.
"""

import uuid
from datetime import datetime, time
from decimal import Decimal
from typing import Annotated, Any

from sqlalchemy import (
    CHAR,
    BigInteger,
    CheckConstraint,
    DateTime,
    Double,
    ForeignKey,
    Identity,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

ROLES = ("CUSTOMER", "RESTAURANT", "RIDER", "ADMIN")
STAFF_ROLES = ("SUPPORT", "OPERATIONS", "SUPER_ADMIN")
APPROVAL_STATUSES = ("PENDING", "APPROVED", "REJECTED", "SUSPENDED")
VEHICLE_TYPES = ("BICYCLE", "SCOOTER", "MOTORCYCLE", "ELECTRIC")
FOOD_TYPES = ("VEG", "EGG", "NON_VEG")
COUPON_KINDS = ("PERCENT", "FLAT", "FREE_DELIVERY")
CODE_PURPOSES = ("SIGN_IN", "REGISTER", "RESET_PASSWORD")
ORDER_STATUSES = ("PLACED", "ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED")
PAYMENT_STATUSES = ("PENDING", "SUCCEEDED", "FAILED", "REFUNDED")
REFUND_STATUSES = ("PENDING", "PROCESSED", "FAILED")
WEBHOOK_STATUSES = ("PROCESSED", "IGNORED", "FAILED")
SESSION_STATUSES = ("SEARCHING", "OFFER_PENDING", "ASSIGNED", "EXHAUSTED", "CANCELLED")
OFFER_STATUSES = ("PENDING", "ACCEPTED", "REJECTED", "EXPIRED", "CANCELLED")
ASSIGNMENT_STATUSES = ("ASSIGNED", "PICKED_UP", "COMPLETED", "CANCELLED")
ACTIVE_ASSIGNMENT = ("ASSIGNED", "PICKED_UP")
CANCELLED_BY = ("CUSTOMER", "RESTAURANT", "ADMIN", "SYSTEM")
ACTOR_TYPES = ("CUSTOMER", "RESTAURANT", "RIDER", "ADMIN", "SYSTEM", "PAYMENT_PROVIDER")
DELAY_REASONS = (
    "RESTAURANT_DELAY",
    "RIDER_UNAVAILABLE",
    "RIDER_TIMEOUT",
    "PICKUP_DELAY",
    "DELIVERY_DELAY",
    "PAYMENT_DELAY",
    "UNKNOWN",
)
CLASSIFIER_TYPES = ("RULE_BASED", "LLM_ASSISTED", "MANUAL")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _one_of(column: str, values: tuple[str, ...]) -> CheckConstraint:
    return CheckConstraint(_in(column, values), name=f"{column}_valid")


def _coordinates(lat: str, lng: str) -> CheckConstraint:
    return CheckConstraint(
        f"{lat} BETWEEN -90 AND 90 AND {lng} BETWEEN -180 AND 180", name="coordinates_valid"
    )


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "pk": "pk_%(table_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "uq": "uq_%(table_name)s_%(column_0_name)s",
        }
    )
    type_annotation_map = {
        datetime: DateTime(timezone=True),
        dict[str, Any]: JSONB,
        float: Double,
    }


Id = Annotated[uuid.UUID, mapped_column(primary_key=True, server_default=text("gen_random_uuid()"))]
Now = Annotated[datetime, mapped_column(server_default=func.now())]
Money = Annotated[int, mapped_column(BigInteger)]
Currency = Annotated[str, mapped_column(CHAR(3), server_default="INR")]


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("email IS NOT NULL OR phone IS NOT NULL", name="has_contact"),
        _one_of("role", ROLES),
        Index(
            "uq_users_email_role",
            text("lower(email)"),
            "role",
            unique=True,
            postgresql_where=text("email IS NOT NULL"),
        ),
        Index("uq_users_google_role", "google_subject", "role", unique=True),
        # Set for staff, and only for staff.
        CheckConstraint("(role = 'ADMIN') = (staff_role IS NOT NULL)", name="staff_have_a_role"),
        CheckConstraint(
            f"staff_role IS NULL OR {_in('staff_role', STAFF_ROLES)}", name="staff_role_valid"
        ),
    )

    id: Mapped[Id]
    email: Mapped[str | None] = mapped_column(String(320))
    phone: Mapped[str | None] = mapped_column(String(32))
    password_hash: Mapped[str | None] = mapped_column(Text)
    google_subject: Mapped[str | None] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(20))
    staff_role: Mapped[str | None] = mapped_column(String(20))
    full_name: Mapped[str | None] = mapped_column(String(120))
    totp_secret: Mapped[str | None] = mapped_column(Text)  # encrypted
    totp_last_step: Mapped[int | None] = mapped_column(BigInteger)
    is_active: Mapped[bool] = mapped_column(server_default=text("true"))
    created_at: Mapped[Now]
    updated_at: Mapped[Now] = mapped_column(onupdate=func.now())


class Reviewed:
    """A business that staff must approve before it can trade."""

    approval_status: Mapped[str] = mapped_column(String(20), server_default="PENDING")
    review_note: Mapped[str | None] = mapped_column(Text)
    submitted_at: Mapped[Now]
    reviewed_at: Mapped[datetime | None]
    reviewed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    licence_number: Mapped[str | None] = mapped_column(String(40))


class Photo(Base):
    """In the database, so one backup holds everything and no file store is needed yet."""

    __tablename__ = "photos"

    id: Mapped[Id]
    content: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[Now]


class Restaurant(Reviewed, Base):
    __tablename__ = "restaurants"
    __table_args__ = (
        _coordinates("latitude", "longitude"),
        _one_of("approval_status", APPROVAL_STATUSES),
        CheckConstraint("NOT is_active OR approval_status = 'APPROVED'", name="approved_to_trade"),
        CheckConstraint("(opens_at IS NULL) = (closes_at IS NULL)", name="hours_complete"),
        CheckConstraint("preparation_minutes BETWEEN 1 AND 180", name="preparation_valid"),
        Index("ix_restaurants_approval", "approval_status", "submitted_at"),
    )

    id: Mapped[Id]
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    address_text: Mapped[str] = mapped_column(Text)
    latitude: Mapped[float]
    longitude: Mapped[float]
    tax_number: Mapped[str | None] = mapped_column(String(20))
    description: Mapped[str | None] = mapped_column(Text)
    cuisines: Mapped[list[str]] = mapped_column(ARRAY(String(40)), server_default=text("'{}'"))
    photo_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("photos.id"))
    opens_at: Mapped[time | None]
    closes_at: Mapped[time | None]
    preparation_minutes: Mapped[int] = mapped_column(server_default=text("20"))
    is_accepting_orders: Mapped[bool] = mapped_column(server_default=text("true"))
    is_active: Mapped[bool] = mapped_column(server_default=text("false"))
    created_at: Mapped[Now]
    updated_at: Mapped[Now] = mapped_column(onupdate=func.now())


class Rider(Reviewed, Base):
    __tablename__ = "riders"
    __table_args__ = (
        CheckConstraint("capacity > 0", name="capacity_positive"),
        CheckConstraint(
            "active_order_count >= 0 AND active_order_count <= capacity", name="within_capacity"
        ),
        _one_of("approval_status", APPROVAL_STATUSES),
        CheckConstraint("NOT is_enabled OR approval_status = 'APPROVED'", name="approved_to_trade"),
        CheckConstraint(
            f"vehicle_type IS NULL OR {_in('vehicle_type', VEHICLE_TYPES)}",
            name="vehicle_type_valid",
        ),
        Index("ix_riders_approval", "approval_status", "submitted_at"),
    )

    id: Mapped[Id]
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), unique=True)
    capacity: Mapped[int] = mapped_column(SmallInteger)
    active_order_count: Mapped[int] = mapped_column(SmallInteger, server_default=text("0"))
    vehicle_type: Mapped[str | None] = mapped_column(String(20))
    vehicle_number: Mapped[str | None] = mapped_column(String(20))
    is_enabled: Mapped[bool] = mapped_column(server_default=text("false"))
    is_accepting_orders: Mapped[bool] = mapped_column(server_default=text("true"))
    created_at: Mapped[Now]
    updated_at: Mapped[Now] = mapped_column(onupdate=func.now())


class MenuItem(Base):
    __tablename__ = "menu_items"
    __table_args__ = (
        CheckConstraint("price_minor >= 0", name="price_not_negative"),
        CheckConstraint(
            f"food_type IS NULL OR {_in('food_type', FOOD_TYPES)}", name="food_type_valid"
        ),
        Index("ix_menu_items_restaurant_available", "restaurant_id", "is_available"),
    )

    id: Mapped[Id]
    restaurant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("restaurants.id"))
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text)
    category: Mapped[str | None] = mapped_column(String(60))
    food_type: Mapped[str | None] = mapped_column(String(10))
    photo_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("photos.id"))
    price_minor: Mapped[Money]
    currency: Mapped[Currency]
    # Sizes and add-ons, in the shape written by app/modules/catalog/options.py.
    option_groups: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default=text("'[]'"))
    is_available: Mapped[bool] = mapped_column(server_default=text("true"))
    created_at: Mapped[Now]
    updated_at: Mapped[Now] = mapped_column(onupdate=func.now())


class Coupon(Base):
    """`value` is a percentage for PERCENT and paise for FLAT. Uses are counted from orders."""

    __tablename__ = "coupons"
    __table_args__ = (
        _one_of("kind", COUPON_KINDS),
        CheckConstraint(
            "value >= 0 AND (kind <> 'PERCENT' OR value BETWEEN 1 AND 90)"
            " AND min_subtotal_minor >= 0",
            name="amounts_valid",
        ),
        CheckConstraint("code = upper(code)", name="code_upper"),
    )

    id: Mapped[Id]
    code: Mapped[str] = mapped_column(String(20), unique=True)
    kind: Mapped[str] = mapped_column(String(20))
    value: Mapped[Money]
    max_discount_minor: Mapped[int | None] = mapped_column(BigInteger)
    min_subtotal_minor: Mapped[Money]
    starts_at: Mapped[Now]
    ends_at: Mapped[datetime | None]
    max_uses: Mapped[int | None]
    max_uses_per_customer: Mapped[int | None]
    first_order_only: Mapped[bool]
    is_listed: Mapped[bool]
    is_active: Mapped[bool] = mapped_column(server_default=text("true"))
    note: Mapped[str | None] = mapped_column(Text)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[Now]


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        _one_of("status", ORDER_STATUSES),
        _one_of("payment_status", PAYMENT_STATUSES),
        _one_of("cancelled_by", CANCELLED_BY),
        CheckConstraint(
            "subtotal_minor >= 0 AND delivery_fee_minor >= 0 AND tax_minor >= 0",
            name="amounts_not_negative",
        ),
        CheckConstraint(
            "total_minor = subtotal_minor + delivery_fee_minor + tax_minor - discount_minor",
            name="total_adds_up",
        ),
        CheckConstraint(
            "discount_minor BETWEEN 0 AND subtotal_minor + delivery_fee_minor",
            name="discount_valid",
        ),
        Index(
            "ix_orders_coupon",
            "coupon_id",
            "customer_id",
            postgresql_where=text("coupon_id IS NOT NULL"),
        ),
        CheckConstraint(
            "delivered_at IS NULL OR cancelled_at IS NULL", name="not_delivered_and_cancelled"
        ),
        CheckConstraint("(pickup_code IS NULL) = (delivery_code IS NULL)", name="codes_together"),
        _coordinates("delivery_latitude", "delivery_longitude"),
        Index("ix_orders_customer_created", "customer_id", text("created_at DESC")),
        Index(
            "ix_orders_restaurant_status_created",
            "restaurant_id",
            "status",
            text("created_at DESC"),
        ),
        Index(
            "ix_orders_unfinished",
            "status",
            "created_at",
            postgresql_where=text("status NOT IN ('DELIVERED', 'CANCELLED')"),
        ),
    )

    id: Mapped[Id]
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    restaurant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("restaurants.id"))
    status: Mapped[str] = mapped_column(String(20), server_default="PLACED")
    payment_status: Mapped[str] = mapped_column(String(20), server_default="PENDING")
    currency: Mapped[Currency]
    subtotal_minor: Mapped[Money]
    delivery_fee_minor: Mapped[Money]
    tax_minor: Mapped[Money]
    discount_minor: Mapped[Money] = mapped_column(server_default=text("0"))
    coupon_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("coupons.id"))
    coupon_code: Mapped[str | None] = mapped_column(String(20))
    total_minor: Mapped[Money]
    delivery_address_text: Mapped[str] = mapped_column(Text)
    delivery_latitude: Mapped[float]
    delivery_longitude: Mapped[float]
    customer_note: Mapped[str | None] = mapped_column(Text)
    # Shown by the rider to the restaurant, and by the customer to the rider.
    pickup_code: Mapped[str | None] = mapped_column(String(4))
    delivery_code: Mapped[str | None] = mapped_column(String(4))
    code_failures: Mapped[int] = mapped_column(SmallInteger, server_default=text("0"))
    code_locked_until: Mapped[datetime | None]
    accepted_at: Mapped[datetime | None]
    ready_by: Mapped[datetime | None]  # when the restaurant said the food would be ready
    ready_at: Mapped[datetime | None]
    picked_up_at: Mapped[datetime | None]
    delivered_at: Mapped[datetime | None]
    cancelled_at: Mapped[datetime | None]
    cancelled_by: Mapped[str | None] = mapped_column(String(20))
    cancelled_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    cancellation_reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[Now]
    updated_at: Mapped[Now] = mapped_column(onupdate=func.now())
    version: Mapped[int] = mapped_column(server_default=text("1"))


class OrderItem(Base):
    __tablename__ = "order_items"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="quantity_positive"),
        CheckConstraint("unit_price_minor >= 0", name="price_not_negative"),
        CheckConstraint("subtotal_minor = unit_price_minor * quantity", name="subtotal_adds_up"),
        Index("ix_order_items_order", "order_id"),
    )

    id: Mapped[Id]
    order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orders.id", ondelete="RESTRICT"))
    menu_item_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("menu_items.id", ondelete="SET NULL")
    )
    item_name: Mapped[str] = mapped_column(String(200))
    unit_price_minor: Mapped[Money]  # including the chosen options
    options: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default=text("'[]'"))
    quantity: Mapped[int]
    subtotal_minor: Mapped[Money]
    created_at: Mapped[Now]


class IdempotencyKey(Base):
    __tablename__ = "idempotency_keys"
    __table_args__ = (
        CheckConstraint(
            "(response_status IS NULL) = (response_body IS NULL)", name="response_complete"
        ),
    )

    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), primary_key=True)
    key: Mapped[str] = mapped_column(String(255), primary_key=True)
    request_hash: Mapped[str] = mapped_column(CHAR(64))
    order_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("orders.id"))
    response_status: Mapped[int | None] = mapped_column(SmallInteger)
    # none_as_null: an unset body must be SQL NULL, not the JSON value null.
    response_body: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    created_at: Mapped[Now]


class Payment(Base):
    __tablename__ = "payments"
    __table_args__ = (
        CheckConstraint("amount_minor >= 0", name="amount_not_negative"),
        _one_of("status", PAYMENT_STATUSES),
        Index(
            "uq_payments_provider_reference",
            "provider",
            "provider_payment_id",
            unique=True,
            postgresql_where=text("provider_payment_id IS NOT NULL"),
        ),
        Index(
            "uq_payments_one_success_per_order",
            "order_id",
            unique=True,
            postgresql_where=text("status IN ('SUCCEEDED', 'REFUNDED')"),
        ),
        Index("ix_payments_order_created", "order_id", text("created_at DESC")),
        _one_of("refund_status", REFUND_STATUSES),
        Index("uq_payments_provider_order", "provider", "provider_order_id", unique=True),
        Index(
            "ix_payments_refunds",
            "refund_requested_at",
            postgresql_where=text("refund_status IS NOT NULL"),
        ),
        Index(
            "ix_payments_unconfirmed",
            "created_at",
            postgresql_where=text("status = 'PENDING' AND provider_order_id IS NOT NULL"),
        ),
    )

    id: Mapped[Id]
    order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orders.id"))
    provider: Mapped[str] = mapped_column(String(40))
    provider_payment_id: Mapped[str | None] = mapped_column(String(160))
    amount_minor: Mapped[Money]
    currency: Mapped[Currency]
    status: Mapped[str] = mapped_column(String(20), server_default="PENDING")
    created_at: Mapped[Now]
    updated_at: Mapped[Now] = mapped_column(onupdate=func.now())
    succeeded_at: Mapped[datetime | None]
    refunded_at: Mapped[datetime | None]
    provider_order_id: Mapped[str | None] = mapped_column(String(160))
    # When the provider was last asked about this payment, or about its refund.
    checked_at: Mapped[datetime | None]
    refund_status: Mapped[str | None] = mapped_column(String(20))
    refund_id: Mapped[str | None] = mapped_column(String(160))
    refund_requested_at: Mapped[datetime | None]
    refund_retries: Mapped[int] = mapped_column(server_default=text("0"))
    refund_error: Mapped[str | None] = mapped_column(String(300))


class WebhookEvent(Base):
    __tablename__ = "webhook_events"
    __table_args__ = (
        _one_of("processing_status", WEBHOOK_STATUSES),
        Index("ix_webhook_events_order_received", "order_id", text("received_at DESC")),
    )

    event_id: Mapped[str] = mapped_column(String(160), primary_key=True)
    provider: Mapped[str] = mapped_column(String(40))
    event_type: Mapped[str] = mapped_column(String(100))
    order_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("orders.id"))
    payload_hash: Mapped[str] = mapped_column(CHAR(64))
    signature_timestamp: Mapped[datetime | None]
    processing_status: Mapped[str] = mapped_column(String(20))
    received_at: Mapped[Now]
    processed_at: Mapped[datetime | None]
    error_code: Mapped[str | None] = mapped_column(String(100))


class DispatchSession(Base):
    __tablename__ = "dispatch_sessions"
    __table_args__ = (
        _one_of("status", SESSION_STATUSES),
        CheckConstraint(
            "search_radius_m > 0 AND search_round > 0 AND attempt_count >= 0",
            name="counters_valid",
        ),
        Index(
            "ix_dispatch_sessions_due",
            "status",
            "next_attempt_at",
            postgresql_where=text("status IN ('SEARCHING', 'EXHAUSTED')"),
        ),
    )

    id: Mapped[Id]
    order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orders.id"), unique=True)
    status: Mapped[str] = mapped_column(String(20), server_default="SEARCHING")
    search_radius_m: Mapped[int]
    search_round: Mapped[int] = mapped_column(server_default=text("1"))
    attempt_count: Mapped[int] = mapped_column(server_default=text("0"))
    next_attempt_at: Mapped[datetime | None]
    last_attempt_at: Mapped[datetime | None]
    last_error_code: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[Now]
    updated_at: Mapped[Now] = mapped_column(onupdate=func.now())


class DispatchOffer(Base):
    __tablename__ = "dispatch_offers"
    __table_args__ = (
        _one_of("status", OFFER_STATUSES),
        CheckConstraint("sequence_no > 0 AND search_round > 0", name="counters_valid"),
        CheckConstraint("distance_m >= 0", name="distance_not_negative"),
        CheckConstraint("expires_at > offered_at", name="expires_after_offered"),
        UniqueConstraint(
            "order_id", "search_round", "rider_id", name="uq_dispatch_offer_order_round_rider"
        ),
        UniqueConstraint("order_id", "sequence_no", name="uq_dispatch_offer_order_sequence"),
        Index(
            "uq_dispatch_offer_one_pending_per_order",
            "order_id",
            unique=True,
            postgresql_where=text("status = 'PENDING'"),
        ),
        Index(
            "ix_dispatch_offers_rider_pending",
            "rider_id",
            text("offered_at DESC"),
            postgresql_where=text("status = 'PENDING'"),
        ),
        Index("ix_dispatch_offers_order_status", "order_id", "status"),
        Index(
            "ix_dispatch_offers_pending_expiry",
            "expires_at",
            postgresql_where=text("status = 'PENDING'"),
        ),
    )

    id: Mapped[Id]
    order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orders.id"))
    rider_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("riders.id"))
    search_round: Mapped[int]
    sequence_no: Mapped[int]
    status: Mapped[str] = mapped_column(String(20), server_default="PENDING")
    distance_m: Mapped[int | None]
    # No default: both must come from one clock_timestamp() call after locks are held.
    offered_at: Mapped[datetime]
    expires_at: Mapped[datetime]
    responded_at: Mapped[datetime | None]
    rejection_reason: Mapped[str | None] = mapped_column(String(100))
    # The order the rider was already collecting, if this one joins that trip.
    batched_with_order_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("orders.id"))
    is_surge: Mapped[bool] = mapped_column(server_default=text("false"))


class Assignment(Base):
    __tablename__ = "rider_assignments"
    __table_args__ = (
        _one_of("status", ASSIGNMENT_STATUSES),
        Index(
            "uq_rider_assignment_one_active_per_order",
            "order_id",
            unique=True,
            postgresql_where=text("status IN ('ASSIGNED', 'PICKED_UP')"),
        ),
        Index(
            "ix_assignments_rider_active",
            "rider_id",
            "status",
            postgresql_where=text("status IN ('ASSIGNED', 'PICKED_UP')"),
        ),
        Index("ix_assignments_order_assigned", "order_id", text("assigned_at DESC")),
    )

    id: Mapped[Id]
    order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orders.id"))
    rider_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("riders.id"))
    status: Mapped[str] = mapped_column(String(20), server_default="ASSIGNED")
    assigned_at: Mapped[Now]
    picked_up_at: Mapped[datetime | None]
    completed_at: Mapped[datetime | None]
    cancelled_at: Mapped[datetime | None]
    release_reason: Mapped[str | None] = mapped_column(String(100))


class OrderMessage(Base):
    """Between a customer and the rider bringing their order."""

    __tablename__ = "order_messages"
    __table_args__ = (
        CheckConstraint("sender_role IN ('CUSTOMER', 'RIDER')", name="sender_valid"),
        Index("ix_order_messages_order", "order_id", "id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orders.id"))
    sender_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    sender_role: Mapped[str] = mapped_column(String(20))
    body: Mapped[str] = mapped_column(String(500))
    sent_at: Mapped[Now]


class OrderEvent(Base):
    """Append-only history. Never update or delete rows."""

    __tablename__ = "order_events"
    __table_args__ = (
        _one_of("actor_type", ACTOR_TYPES),
        Index("ix_order_events_order_time", "order_id", "occurred_at"),
        Index("ix_order_events_type_time", "event_type", "occurred_at"),
    )

    id: Mapped[Id]
    order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orders.id"))
    event_type: Mapped[str] = mapped_column(String(80))
    previous_status: Mapped[str | None] = mapped_column(String(20))
    new_status: Mapped[str | None] = mapped_column(String(20))
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    actor_type: Mapped[str] = mapped_column(String(20))
    # "metadata" is reserved on declarative classes.
    details: Mapped[dict[str, Any]] = mapped_column("metadata", server_default=text("'{}'::jsonb"))
    # clock_timestamp: events written in one transaction must still sort correctly.
    occurred_at: Mapped[datetime] = mapped_column(server_default=func.clock_timestamp())


class OutboxEvent(Base):
    __tablename__ = "outbox_events"
    __table_args__ = (
        CheckConstraint("attempts >= 0", name="attempts_not_negative"),
        Index(
            "ix_outbox_pending",
            "available_at",
            "created_at",
            postgresql_where=text("published_at IS NULL"),
        ),
        Index("ix_outbox_aggregate", "aggregate_type", "aggregate_id", "created_at"),
    )

    id: Mapped[Id]
    aggregate_type: Mapped[str] = mapped_column(String(50))
    aggregate_id: Mapped[uuid.UUID]
    event_type: Mapped[str] = mapped_column(String(100))
    payload: Mapped[dict[str, Any]]
    created_at: Mapped[datetime] = mapped_column(server_default=func.clock_timestamp())
    available_at: Mapped[Now]
    published_at: Mapped[datetime | None]
    attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    locked_at: Mapped[datetime | None]
    locked_by: Mapped[str | None] = mapped_column(String(100))
    last_error: Mapped[str | None] = mapped_column(Text)


class DelayAssessment(Base):
    __tablename__ = "delay_assessments"
    __table_args__ = (
        _one_of("reason_code", DELAY_REASONS),
        _one_of("classifier_type", CLASSIFIER_TYPES),
        CheckConstraint("confidence BETWEEN 0 AND 1", name="confidence_valid"),
        Index("ix_delay_assessments_order_created", "order_id", text("created_at DESC")),
        Index("ix_delay_assessments_reason_created", "reason_code", text("created_at DESC")),
    )

    id: Mapped[Id]
    order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orders.id"))
    reason_code: Mapped[str] = mapped_column(String(40))
    evidence: Mapped[dict[str, Any]]
    classifier_type: Mapped[str] = mapped_column(String(30))
    confidence: Mapped[Decimal | None] = mapped_column(Numeric(4, 3))
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[Now]


class AuthSession(Base):
    """One signed-in device. Refresh tokens are stored only as hashes."""

    __tablename__ = "auth_sessions"
    __table_args__ = (Index("ix_auth_sessions_user", "user_id", text("last_used_at DESC")),)

    id: Mapped[Id]
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    token_hash: Mapped[str] = mapped_column(CHAR(64))
    previous_token_hash: Mapped[str | None] = mapped_column(CHAR(64))
    device: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[Now]
    last_used_at: Mapped[Now]
    expires_at: Mapped[datetime]
    revoked_at: Mapped[datetime | None]


class AuthCode(Base):
    """A one-time code sent by email, and what happens when it is confirmed."""

    __tablename__ = "auth_codes"
    __table_args__ = (
        _one_of("purpose", CODE_PURPOSES),
        _one_of("role", ROLES),
        Index("ix_auth_codes_email_created", "email", "role", "created_at"),
    )

    id: Mapped[Id]
    purpose: Mapped[str] = mapped_column(String(20))
    role: Mapped[str] = mapped_column(String(20))
    email: Mapped[str] = mapped_column(String(320))
    code_hash: Mapped[str] = mapped_column(CHAR(64))
    details: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    tries: Mapped[int] = mapped_column(SmallInteger, server_default=text("0"))
    created_at: Mapped[Now]
    expires_at: Mapped[datetime]
    used_at: Mapped[datetime | None]


class CustomerAddress(Base):
    __tablename__ = "customer_addresses"
    __table_args__ = (
        _coordinates("latitude", "longitude"),
        Index("ix_customer_addresses_user", "user_id", "created_at"),
    )

    id: Mapped[Id]
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    label: Mapped[str] = mapped_column(String(40))
    address_text: Mapped[str] = mapped_column(Text)
    latitude: Mapped[float]
    longitude: Mapped[float]
    created_at: Mapped[Now]
    updated_at: Mapped[Now] = mapped_column(onupdate=func.now())


class AuditEntry(Base):
    """What staff did. A trigger refuses updates and deletes."""

    __tablename__ = "audit_log"
    __table_args__ = (Index("ix_audit_log_time", text("occurred_at DESC")),)

    id: Mapped[Id]
    actor_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    action: Mapped[str] = mapped_column(String(60))
    subject_type: Mapped[str] = mapped_column(String(30))
    subject_id: Mapped[uuid.UUID]
    details: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    occurred_at: Mapped[datetime] = mapped_column(server_default=func.clock_timestamp())
