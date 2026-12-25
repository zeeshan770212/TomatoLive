"""Delay assessments."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "delay_assessments",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("reason_code", sa.String(length=40), nullable=False),
        sa.Column("evidence", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("classifier_type", sa.String(length=30), nullable=False),
        sa.Column("confidence", sa.Numeric(precision=4, scale=3), nullable=True),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "classifier_type IN ('RULE_BASED', 'LLM_ASSISTED', 'MANUAL')",
            name=op.f("ck_delay_assessments_classifier_type_valid"),
        ),
        sa.CheckConstraint(
            "reason_code IN ('RESTAURANT_DELAY', 'RIDER_UNAVAILABLE', 'RIDER_TIMEOUT', 'PICKUP_DELAY', 'DELIVERY_DELAY', 'PAYMENT_DELAY', 'UNKNOWN')",
            name=op.f("ck_delay_assessments_reason_code_valid"),
        ),
        sa.CheckConstraint(
            "confidence BETWEEN 0 AND 1", name=op.f("ck_delay_assessments_confidence_valid")
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["users.id"],
            name=op.f("fk_delay_assessments_created_by_user_id"),
        ),
        sa.ForeignKeyConstraint(
            ["order_id"], ["orders.id"], name=op.f("fk_delay_assessments_order_id")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_delay_assessments")),
    )
    op.create_index(
        "ix_delay_assessments_order_created",
        "delay_assessments",
        ["order_id", sa.literal_column("created_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_delay_assessments_reason_created",
        "delay_assessments",
        ["reason_code", sa.literal_column("created_at DESC")],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_delay_assessments_reason_created", table_name="delay_assessments")
    op.drop_index("ix_delay_assessments_order_created", table_name="delay_assessments")
    op.drop_table("delay_assessments")
