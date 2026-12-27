"""Payments through a gateway, and refunds that are carried out."""

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("payments", sa.Column("provider_order_id", sa.String(160)))
    op.add_column("payments", sa.Column("checked_at", sa.DateTime(timezone=True)))
    op.add_column("payments", sa.Column("refund_status", sa.String(20)))
    op.add_column("payments", sa.Column("refund_id", sa.String(160)))
    op.add_column("payments", sa.Column("refund_requested_at", sa.DateTime(timezone=True)))
    op.add_column(
        "payments",
        sa.Column("refund_retries", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )
    op.add_column("payments", sa.Column("refund_error", sa.String(300)))
    op.create_check_constraint(
        op.f("ck_payments_refund_status_valid"),
        "payments",
        "refund_status IN ('PENDING', 'PROCESSED', 'FAILED')",
    )
    op.create_index(
        "uq_payments_provider_order", "payments", ["provider", "provider_order_id"], unique=True
    )
    op.create_index(
        "ix_payments_refunds",
        "payments",
        ["refund_requested_at"],
        postgresql_where=sa.text("refund_status IS NOT NULL"),
    )
    op.create_index(
        "ix_payments_unconfirmed",
        "payments",
        ["created_at"],
        postgresql_where=sa.text("status = 'PENDING' AND provider_order_id IS NOT NULL"),
    )
    # Until now a paid order that was cancelled only left a note that money was owed.
    op.execute(
        "UPDATE payments SET refund_status = 'PENDING',"
        " refund_requested_at = COALESCE(o.cancelled_at, now())"
        " FROM orders o WHERE o.id = payments.order_id"
        " AND o.status = 'CANCELLED' AND payments.status = 'SUCCEEDED'"
    )


def downgrade() -> None:
    op.drop_index("ix_payments_unconfirmed", "payments")
    op.drop_index("ix_payments_refunds", "payments")
    op.drop_index("uq_payments_provider_order", "payments")
    op.drop_constraint(op.f("ck_payments_refund_status_valid"), "payments")
    for column in (
        "refund_error",
        "refund_retries",
        "refund_requested_at",
        "refund_id",
        "refund_status",
        "checked_at",
        "provider_order_id",
    ):
        op.drop_column("payments", column)
