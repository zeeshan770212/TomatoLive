"""Accounts that sign in with Google."""

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("google_subject", sa.String(255)))
    op.create_index("uq_users_google_role", "users", ["google_subject", "role"], unique=True)


def downgrade() -> None:
    op.drop_index("uq_users_google_role", "users")
    op.drop_column("users", "google_subject")
