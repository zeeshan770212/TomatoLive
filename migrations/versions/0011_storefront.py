"""What customers see before ordering: photos, cuisines, hours, categories, and veg marks."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "photos",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("content", sa.LargeBinary(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_photos")),
    )
    for table in ("restaurants", "menu_items"):
        op.add_column(table, sa.Column("photo_id", sa.Uuid()))
        op.create_foreign_key(op.f(f"fk_{table}_photo_id"), table, "photos", ["photo_id"], ["id"])
    op.add_column("restaurants", sa.Column("description", sa.Text()))
    op.add_column(
        "restaurants",
        sa.Column(
            "cuisines",
            postgresql.ARRAY(sa.String(40)),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
    )
    op.add_column("restaurants", sa.Column("opens_at", sa.Time()))
    op.add_column("restaurants", sa.Column("closes_at", sa.Time()))
    op.add_column(
        "restaurants",
        sa.Column(
            "is_accepting_orders", sa.Boolean(), server_default=sa.text("true"), nullable=False
        ),
    )
    op.create_check_constraint(
        op.f("ck_restaurants_hours_complete"),
        "restaurants",
        "(opens_at IS NULL) = (closes_at IS NULL)",
    )
    op.add_column("menu_items", sa.Column("category", sa.String(60)))
    op.add_column("menu_items", sa.Column("food_type", sa.String(10)))
    op.create_check_constraint(
        op.f("ck_menu_items_food_type_valid"),
        "menu_items",
        "food_type IS NULL OR food_type IN ('VEG', 'EGG', 'NON_VEG')",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_menu_items_food_type_valid"), "menu_items")
    op.drop_constraint(op.f("ck_restaurants_hours_complete"), "restaurants")
    for column in ("category", "food_type", "photo_id"):
        op.drop_column("menu_items", column)
    for column in (
        "description",
        "cuisines",
        "photo_id",
        "opens_at",
        "closes_at",
        "is_accepting_orders",
    ):
        op.drop_column("restaurants", column)
    op.drop_table("photos")
