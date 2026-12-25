"""Real bills: sizes and add-ons, delivery fees, tax, and coupons."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

TOTAL = "subtotal_minor + delivery_fee_minor + tax_minor"


def upgrade() -> None:
    now = sa.text("now()")
    op.create_table(
        "coupons",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("code", sa.String(20), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("value", sa.BigInteger(), nullable=False),
        sa.Column("max_discount_minor", sa.BigInteger()),
        sa.Column("min_subtotal_minor", sa.BigInteger(), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), server_default=now, nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True)),
        sa.Column("max_uses", sa.Integer()),
        sa.Column("max_uses_per_customer", sa.Integer()),
        sa.Column("first_order_only", sa.Boolean(), nullable=False),
        sa.Column("is_listed", sa.Boolean(), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("note", sa.Text()),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=now, nullable=False),
        sa.CheckConstraint(
            "kind IN ('PERCENT', 'FLAT', 'FREE_DELIVERY')", name=op.f("ck_coupons_kind_valid")
        ),
        sa.CheckConstraint(
            "value >= 0 AND (kind <> 'PERCENT' OR value BETWEEN 1 AND 90)"
            " AND min_subtotal_minor >= 0",
            name=op.f("ck_coupons_amounts_valid"),
        ),
        sa.CheckConstraint("code = upper(code)", name=op.f("ck_coupons_code_upper")),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"], ["users.id"], name=op.f("fk_coupons_created_by_user_id")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_coupons")),
        sa.UniqueConstraint("code", name=op.f("uq_coupons_code")),
    )
    empty = sa.text("'[]'")
    op.add_column(
        "menu_items",
        sa.Column("option_groups", postgresql.JSONB(), server_default=empty, nullable=False),
    )
    op.add_column(
        "order_items",
        sa.Column("options", postgresql.JSONB(), server_default=empty, nullable=False),
    )
    op.add_column(
        "orders",
        sa.Column("discount_minor", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
    )
    op.add_column("orders", sa.Column("coupon_id", sa.Uuid()))
    op.add_column("orders", sa.Column("coupon_code", sa.String(20)))
    op.create_foreign_key(op.f("fk_orders_coupon_id"), "orders", "coupons", ["coupon_id"], ["id"])
    op.create_index(
        "ix_orders_coupon",
        "orders",
        ["coupon_id", "customer_id"],
        postgresql_where=sa.text("coupon_id IS NOT NULL"),
    )
    op.drop_constraint(op.f("ck_orders_total_adds_up"), "orders")
    op.create_check_constraint(
        op.f("ck_orders_total_adds_up"), "orders", f"total_minor = {TOTAL} - discount_minor"
    )
    op.create_check_constraint(
        op.f("ck_orders_discount_valid"),
        "orders",
        "discount_minor BETWEEN 0 AND subtotal_minor + delivery_fee_minor",
    )


def downgrade() -> None:
    """Refused by the total check while any order has a discount: its bill would be wrong."""
    op.drop_constraint(op.f("ck_orders_discount_valid"), "orders")
    op.drop_constraint(op.f("ck_orders_total_adds_up"), "orders")
    op.create_check_constraint(op.f("ck_orders_total_adds_up"), "orders", f"total_minor = {TOTAL}")
    op.drop_index("ix_orders_coupon", "orders")
    for column in ("coupon_code", "coupon_id", "discount_minor"):
        op.drop_column("orders", column)
    op.drop_column("order_items", "options")
    op.drop_column("menu_items", "option_groups")
    op.drop_table("coupons")
