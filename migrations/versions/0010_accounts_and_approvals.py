"""Separate accounts per role, sessions, codes, approvals, addresses, and the audit log."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

ID = {"server_default": sa.text("gen_random_uuid()"), "nullable": False}
NOW = {"server_default": sa.text("now()"), "nullable": False}


def _time(name: str, **options: object) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), **options)


def _reviewed(table: str) -> None:
    op.add_column(
        table,
        sa.Column("approval_status", sa.String(20), server_default="APPROVED", nullable=False),
    )
    # Businesses that were already trading keep trading; new ones wait for review.
    op.alter_column(table, "approval_status", server_default="PENDING")
    op.add_column(table, sa.Column("review_note", sa.Text()))
    op.add_column(table, _time("submitted_at", **NOW))
    op.add_column(table, _time("reviewed_at"))
    op.add_column(table, sa.Column("reviewed_by_user_id", sa.Uuid()))
    op.create_foreign_key(
        op.f(f"fk_{table}_reviewed_by_user_id"), table, "users", ["reviewed_by_user_id"], ["id"]
    )
    op.add_column(table, sa.Column("licence_number", sa.String(40)))
    op.create_check_constraint(
        op.f(f"ck_{table}_approval_status_valid"),
        table,
        "approval_status IN ('PENDING', 'APPROVED', 'REJECTED', 'SUSPENDED')",
    )
    op.create_index(f"ix_{table}_approval", table, ["approval_status", "submitted_at"])


def upgrade() -> None:
    op.add_column("users", sa.Column("staff_role", sa.String(20)))
    op.add_column("users", sa.Column("full_name", sa.String(120)))
    op.add_column("users", sa.Column("totp_secret", sa.Text()))
    op.add_column("users", sa.Column("totp_last_step", sa.BigInteger()))
    op.execute("UPDATE users SET staff_role = 'SUPER_ADMIN' WHERE role = 'ADMIN'")
    op.create_check_constraint(
        op.f("ck_users_staff_have_a_role"), "users", "(role = 'ADMIN') = (staff_role IS NOT NULL)"
    )
    op.create_check_constraint(
        op.f("ck_users_staff_role_valid"),
        "users",
        "staff_role IS NULL OR staff_role IN ('SUPPORT', 'OPERATIONS', 'SUPER_ADMIN')",
    )
    op.drop_index("uq_users_phone", "users")
    op.drop_index("uq_users_email_lower", "users")
    op.create_index(
        "uq_users_email_role",
        "users",
        [sa.literal_column("lower(email)"), "role"],
        unique=True,
        postgresql_where=sa.text("email IS NOT NULL"),
    )

    _reviewed("restaurants")
    op.add_column("restaurants", sa.Column("tax_number", sa.String(20)))
    op.alter_column("restaurants", "is_active", server_default=sa.text("false"))
    op.create_check_constraint(
        op.f("ck_restaurants_approved_to_trade"),
        "restaurants",
        "NOT is_active OR approval_status = 'APPROVED'",
    )

    _reviewed("riders")
    op.add_column("riders", sa.Column("vehicle_type", sa.String(20)))
    op.add_column("riders", sa.Column("vehicle_number", sa.String(20)))
    op.alter_column("riders", "is_enabled", server_default=sa.text("false"))
    op.create_check_constraint(
        op.f("ck_riders_approved_to_trade"),
        "riders",
        "NOT is_enabled OR approval_status = 'APPROVED'",
    )
    op.create_check_constraint(
        op.f("ck_riders_vehicle_type_valid"),
        "riders",
        "vehicle_type IS NULL OR vehicle_type IN ('BICYCLE', 'SCOOTER', 'MOTORCYCLE', 'ELECTRIC')",
    )

    op.create_table(
        "auth_sessions",
        sa.Column("id", sa.Uuid(), **ID),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("token_hash", sa.CHAR(64), nullable=False),
        sa.Column("previous_token_hash", sa.CHAR(64)),
        sa.Column("device", sa.String(200)),
        _time("created_at", **NOW),
        _time("last_used_at", **NOW),
        _time("expires_at", nullable=False),
        _time("revoked_at"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_auth_sessions_user_id")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_auth_sessions")),
    )
    op.create_index(
        "ix_auth_sessions_user",
        "auth_sessions",
        ["user_id", sa.literal_column("last_used_at DESC")],
    )

    op.create_table(
        "auth_codes",
        sa.Column("id", sa.Uuid(), **ID),
        sa.Column("purpose", sa.String(20), nullable=False),
        sa.Column("role", sa.String(20), nullable=False),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("code_hash", sa.CHAR(64), nullable=False),
        sa.Column(
            "details", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False
        ),
        sa.Column("tries", sa.SmallInteger(), server_default=sa.text("0"), nullable=False),
        _time("created_at", **NOW),
        _time("expires_at", nullable=False),
        _time("used_at"),
        sa.CheckConstraint(
            "purpose IN ('SIGN_IN', 'REGISTER', 'RESET_PASSWORD')",
            name=op.f("ck_auth_codes_purpose_valid"),
        ),
        sa.CheckConstraint(
            "role IN ('CUSTOMER', 'RESTAURANT', 'RIDER', 'ADMIN')",
            name=op.f("ck_auth_codes_role_valid"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_auth_codes")),
    )
    op.create_index("ix_auth_codes_email_created", "auth_codes", ["email", "role", "created_at"])

    op.create_table(
        "customer_addresses",
        sa.Column("id", sa.Uuid(), **ID),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("label", sa.String(40), nullable=False),
        sa.Column("address_text", sa.Text(), nullable=False),
        sa.Column("latitude", sa.Double(), nullable=False),
        sa.Column("longitude", sa.Double(), nullable=False),
        _time("created_at", **NOW),
        _time("updated_at", **NOW),
        sa.CheckConstraint(
            "latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180",
            name=op.f("ck_customer_addresses_coordinates_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_customer_addresses_user_id")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_customer_addresses")),
    )
    op.create_index("ix_customer_addresses_user", "customer_addresses", ["user_id", "created_at"])

    op.create_table(
        "audit_log",
        sa.Column("id", sa.Uuid(), **ID),
        sa.Column("actor_user_id", sa.Uuid(), nullable=False),
        sa.Column("action", sa.String(60), nullable=False),
        sa.Column("subject_type", sa.String(30), nullable=False),
        sa.Column("subject_id", sa.Uuid(), nullable=False),
        sa.Column(
            "details", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False
        ),
        _time("occurred_at", server_default=sa.text("clock_timestamp()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["actor_user_id"], ["users.id"], name=op.f("fk_audit_log_actor_user_id")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_log")),
    )
    op.create_index("ix_audit_log_time", "audit_log", [sa.literal_column("occurred_at DESC")])
    op.execute(
        "CREATE FUNCTION refuse_audit_change() RETURNS trigger LANGUAGE plpgsql AS "
        "$$ BEGIN RAISE EXCEPTION 'audit_log is append-only'; END $$"
    )
    op.execute(
        "CREATE TRIGGER audit_log_append_only BEFORE UPDATE OR DELETE ON audit_log "
        "FOR EACH ROW EXECUTE FUNCTION refuse_audit_change()"
    )


def downgrade() -> None:
    """Fails if one email or phone is used by several accounts, which the old schema forbids."""
    op.drop_table("audit_log")
    op.execute("DROP FUNCTION refuse_audit_change()")
    for table in ("customer_addresses", "auth_codes", "auth_sessions"):
        op.drop_table(table)
    for table, flag in (("riders", "is_enabled"), ("restaurants", "is_active")):
        op.drop_constraint(op.f(f"ck_{table}_approved_to_trade"), table)
        op.alter_column(table, flag, server_default=sa.text("true"))
        op.drop_index(f"ix_{table}_approval", table)
        for column in (
            "approval_status",
            "review_note",
            "submitted_at",
            "reviewed_at",
            "reviewed_by_user_id",
            "licence_number",
        ):
            op.drop_column(table, column)
    op.drop_column("riders", "vehicle_type")
    op.drop_column("riders", "vehicle_number")
    op.drop_column("restaurants", "tax_number")
    op.drop_index("uq_users_email_role", "users")
    op.create_index(
        "uq_users_email_lower",
        "users",
        [sa.literal_column("lower(email)")],
        unique=True,
        postgresql_where=sa.text("email IS NOT NULL"),
    )
    op.create_index(
        "uq_users_phone",
        "users",
        ["phone"],
        unique=True,
        postgresql_where=sa.text("phone IS NOT NULL"),
    )
    op.drop_constraint(op.f("ck_users_staff_have_a_role"), "users")
    for column in ("staff_role", "full_name", "totp_secret", "totp_last_step"):
        op.drop_column("users", column)
