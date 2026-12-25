"""Index for the offer expiry sweeper."""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_dispatch_offers_pending_expiry",
        "dispatch_offers",
        ["expires_at"],
        unique=False,
        postgresql_where=sa.text("status = 'PENDING'"),
    )


def downgrade() -> None:
    op.drop_index(
        "ix_dispatch_offers_pending_expiry",
        table_name="dispatch_offers",
        postgresql_where=sa.text("status = 'PENDING'"),
    )
