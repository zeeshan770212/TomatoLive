"""Record which offers added an order to a trip, and which were made during a surge."""

import sqlalchemy as sa
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("dispatch_offers", sa.Column("batched_with_order_id", sa.Uuid()))
    op.create_foreign_key(
        op.f("fk_dispatch_offers_batched_with_order_id_orders"),
        "dispatch_offers",
        "orders",
        ["batched_with_order_id"],
        ["id"],
    )
    op.add_column(
        "dispatch_offers",
        sa.Column("is_surge", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("dispatch_offers", "is_surge")
    op.drop_column("dispatch_offers", "batched_with_order_id")
