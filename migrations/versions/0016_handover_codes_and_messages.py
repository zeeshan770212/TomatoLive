"""Codes that prove who took the food, and messages between customer and rider."""

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Orders already on their way have no codes, and finish without them.
    op.add_column("orders", sa.Column("pickup_code", sa.String(4)))
    op.add_column("orders", sa.Column("delivery_code", sa.String(4)))
    op.add_column(
        "orders",
        sa.Column("code_failures", sa.SmallInteger(), server_default=sa.text("0"), nullable=False),
    )
    op.add_column("orders", sa.Column("code_locked_until", sa.DateTime(timezone=True)))
    op.create_check_constraint(
        op.f("ck_orders_codes_together"),
        "orders",
        "(pickup_code IS NULL) = (delivery_code IS NULL)",
    )
    op.create_table(
        "order_messages",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("sender_user_id", sa.Uuid(), nullable=False),
        sa.Column("sender_role", sa.String(20), nullable=False),
        sa.Column("body", sa.String(500), nullable=False),
        sa.Column(
            "sent_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.CheckConstraint(
            "sender_role IN ('CUSTOMER', 'RIDER')", name=op.f("ck_order_messages_sender_valid")
        ),
        sa.ForeignKeyConstraint(
            ["order_id"], ["orders.id"], name=op.f("fk_order_messages_order_id_orders")
        ),
        sa.ForeignKeyConstraint(
            ["sender_user_id"], ["users.id"], name=op.f("fk_order_messages_sender_user_id_users")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_order_messages")),
    )
    op.create_index("ix_order_messages_order", "order_messages", ["order_id", "id"])


def downgrade() -> None:
    op.drop_table("order_messages")
    op.drop_constraint(op.f("ck_orders_codes_together"), "orders")
    for column in ("code_locked_until", "code_failures", "delivery_code", "pickup_code"):
        op.drop_column("orders", column)
