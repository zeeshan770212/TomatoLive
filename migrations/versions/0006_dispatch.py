"""Dispatch sessions, offers, and assignments."""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "dispatch_offers",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("rider_id", sa.Uuid(), nullable=False),
        sa.Column("search_round", sa.Integer(), nullable=False),
        sa.Column("sequence_no", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=20), server_default="PENDING", nullable=False),
        sa.Column("distance_m", sa.Integer(), nullable=True),
        sa.Column("offered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("responded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rejection_reason", sa.String(length=100), nullable=True),
        sa.CheckConstraint(
            "status IN ('PENDING', 'ACCEPTED', 'REJECTED', 'EXPIRED', 'CANCELLED')",
            name=op.f("ck_dispatch_offers_status_valid"),
        ),
        sa.CheckConstraint(
            "distance_m >= 0", name=op.f("ck_dispatch_offers_distance_not_negative")
        ),
        sa.CheckConstraint(
            "expires_at > offered_at", name=op.f("ck_dispatch_offers_expires_after_offered")
        ),
        sa.CheckConstraint(
            "sequence_no > 0 AND search_round > 0", name=op.f("ck_dispatch_offers_counters_valid")
        ),
        sa.ForeignKeyConstraint(
            ["order_id"], ["orders.id"], name=op.f("fk_dispatch_offers_order_id")
        ),
        sa.ForeignKeyConstraint(
            ["rider_id"], ["riders.id"], name=op.f("fk_dispatch_offers_rider_id")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_dispatch_offers")),
        sa.UniqueConstraint(
            "order_id", "search_round", "rider_id", name="uq_dispatch_offer_order_round_rider"
        ),
        sa.UniqueConstraint("order_id", "sequence_no", name="uq_dispatch_offer_order_sequence"),
    )
    op.create_index(
        "ix_dispatch_offers_order_status", "dispatch_offers", ["order_id", "status"], unique=False
    )
    op.create_index(
        "ix_dispatch_offers_rider_pending",
        "dispatch_offers",
        ["rider_id", sa.literal_column("offered_at DESC")],
        unique=False,
        postgresql_where=sa.text("status = 'PENDING'"),
    )
    op.create_index(
        "uq_dispatch_offer_one_pending_per_order",
        "dispatch_offers",
        ["order_id"],
        unique=True,
        postgresql_where=sa.text("status = 'PENDING'"),
    )
    op.create_table(
        "dispatch_sessions",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=20), server_default="SEARCHING", nullable=False),
        sa.Column("search_radius_m", sa.Integer(), nullable=False),
        sa.Column("search_round", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("attempt_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_code", sa.String(length=100), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('SEARCHING', 'OFFER_PENDING', 'ASSIGNED', 'EXHAUSTED', 'CANCELLED')",
            name=op.f("ck_dispatch_sessions_status_valid"),
        ),
        sa.CheckConstraint(
            "search_radius_m > 0 AND search_round > 0 AND attempt_count >= 0",
            name=op.f("ck_dispatch_sessions_counters_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["order_id"], ["orders.id"], name=op.f("fk_dispatch_sessions_order_id")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_dispatch_sessions")),
        sa.UniqueConstraint("order_id", name=op.f("uq_dispatch_sessions_order_id")),
    )
    op.create_index(
        "ix_dispatch_sessions_due",
        "dispatch_sessions",
        ["status", "next_attempt_at"],
        unique=False,
        postgresql_where=sa.text("status IN ('SEARCHING', 'EXHAUSTED')"),
    )
    op.create_table(
        "rider_assignments",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("rider_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=20), server_default="ASSIGNED", nullable=False),
        sa.Column(
            "assigned_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("picked_up_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("release_reason", sa.String(length=100), nullable=True),
        sa.CheckConstraint(
            "status IN ('ASSIGNED', 'PICKED_UP', 'COMPLETED', 'CANCELLED')",
            name=op.f("ck_rider_assignments_status_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["order_id"], ["orders.id"], name=op.f("fk_rider_assignments_order_id")
        ),
        sa.ForeignKeyConstraint(
            ["rider_id"], ["riders.id"], name=op.f("fk_rider_assignments_rider_id")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_rider_assignments")),
    )
    op.create_index(
        "ix_assignments_order_assigned",
        "rider_assignments",
        ["order_id", sa.literal_column("assigned_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_assignments_rider_active",
        "rider_assignments",
        ["rider_id", "status"],
        unique=False,
        postgresql_where=sa.text("status IN ('ASSIGNED', 'PICKED_UP')"),
    )
    op.create_index(
        "uq_rider_assignment_one_active_per_order",
        "rider_assignments",
        ["order_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('ASSIGNED', 'PICKED_UP')"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_rider_assignment_one_active_per_order",
        table_name="rider_assignments",
        postgresql_where=sa.text("status IN ('ASSIGNED', 'PICKED_UP')"),
    )
    op.drop_index(
        "ix_assignments_rider_active",
        table_name="rider_assignments",
        postgresql_where=sa.text("status IN ('ASSIGNED', 'PICKED_UP')"),
    )
    op.drop_index("ix_assignments_order_assigned", table_name="rider_assignments")
    op.drop_table("rider_assignments")
    op.drop_index(
        "ix_dispatch_sessions_due",
        table_name="dispatch_sessions",
        postgresql_where=sa.text("status IN ('SEARCHING', 'EXHAUSTED')"),
    )
    op.drop_table("dispatch_sessions")
    op.drop_index(
        "uq_dispatch_offer_one_pending_per_order",
        table_name="dispatch_offers",
        postgresql_where=sa.text("status = 'PENDING'"),
    )
    op.drop_index(
        "ix_dispatch_offers_rider_pending",
        table_name="dispatch_offers",
        postgresql_where=sa.text("status = 'PENDING'"),
    )
    op.drop_index("ix_dispatch_offers_order_status", table_name="dispatch_offers")
    op.drop_table("dispatch_offers")
