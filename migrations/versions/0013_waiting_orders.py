"""Orders that cannot wait for ever: promised times, and who cancelled."""

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "restaurants",
        sa.Column(
            "preparation_minutes", sa.Integer(), server_default=sa.text("20"), nullable=False
        ),
    )
    op.create_check_constraint(
        op.f("ck_restaurants_preparation_valid"),
        "restaurants",
        "preparation_minutes BETWEEN 1 AND 180",
    )
    op.add_column("orders", sa.Column("ready_by", sa.DateTime(timezone=True)))
    op.add_column("orders", sa.Column("cancelled_by", sa.String(20)))
    op.execute(
        "UPDATE orders SET cancelled_by = e.actor_type FROM order_events e"
        " WHERE e.order_id = orders.id AND e.event_type = 'ORDER_CANCELLED'"
    )
    op.create_check_constraint(
        op.f("ck_orders_cancelled_by_valid"),
        "orders",
        "cancelled_by IN ('CUSTOMER', 'RESTAURANT', 'ADMIN', 'SYSTEM')",
    )
    op.create_index(
        "ix_orders_unfinished",
        "orders",
        ["status", "created_at"],
        postgresql_where=sa.text("status NOT IN ('DELIVERED', 'CANCELLED')"),
    )


def downgrade() -> None:
    op.drop_index("ix_orders_unfinished", table_name="orders")
    op.drop_constraint(op.f("ck_orders_cancelled_by_valid"), "orders")
    op.drop_column("orders", "cancelled_by")
    op.drop_column("orders", "ready_by")
    op.drop_constraint(op.f("ck_restaurants_preparation_valid"), "restaurants")
    op.drop_column("restaurants", "preparation_minutes")
