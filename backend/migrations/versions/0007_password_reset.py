"""Add password reset tokens and outbox support for password reset emails.

Also adds a retention index for rate-limit events.

Revision ID: 0007_password_reset
Revises: 0006_notifications
Create Date: 2026-12-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_password_reset"
down_revision: str | Sequence[str] | None = "0006_notifications"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_KIND_CHECK = "kind IN ('missed', 'failure', 'recovery', 'password_reset')"
_TARGET_CHECK = (
    "(kind = 'password_reset' AND monitor_id IS NULL AND incident_id IS NULL) OR "
    "(kind IN ('missed', 'failure', 'recovery') "
    "AND monitor_id IS NOT NULL AND incident_id IS NOT NULL)"
)


def upgrade() -> None:
    op.create_table(
        "password_reset_tokens",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("token_hash", sa.LargeBinary(length=32), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_password_reset_tokens_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_password_reset_tokens")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_password_reset_tokens_token_hash")),
    )
    op.create_index(
        "ix_password_reset_tokens_user_id",
        "password_reset_tokens",
        ["user_id"],
        unique=False,
    )
    op.create_index(
        "ix_password_reset_tokens_expires_at",
        "password_reset_tokens",
        ["expires_at"],
        unique=False,
    )

    op.drop_constraint(op.f("ck_notifications_kind_valid"), "notifications", type_="check")
    op.alter_column("notifications", "monitor_id", existing_type=sa.Uuid(), nullable=True)
    op.alter_column("notifications", "incident_id", existing_type=sa.BigInteger(), nullable=True)
    op.create_check_constraint(
        op.f("ck_notifications_kind_valid"),
        "notifications",
        _KIND_CHECK,
    )
    op.create_check_constraint(
        op.f("ck_notifications_target_consistent"),
        "notifications",
        _TARGET_CHECK,
    )

    op.create_index(
        "ix_rate_limit_events_occurred_at",
        "rate_limit_events",
        ["occurred_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_rate_limit_events_occurred_at", table_name="rate_limit_events")

    # Password-reset notifications cannot satisfy the old non-null target checks.
    op.execute("DELETE FROM notifications WHERE kind = 'password_reset'")
    op.drop_constraint(op.f("ck_notifications_target_consistent"), "notifications", type_="check")
    op.drop_constraint(op.f("ck_notifications_kind_valid"), "notifications", type_="check")
    op.alter_column("notifications", "incident_id", existing_type=sa.BigInteger(), nullable=False)
    op.alter_column("notifications", "monitor_id", existing_type=sa.Uuid(), nullable=False)
    op.create_check_constraint(
        op.f("ck_notifications_kind_valid"),
        "notifications",
        "kind IN ('missed', 'failure', 'recovery')",
    )

    op.drop_index("ix_password_reset_tokens_expires_at", table_name="password_reset_tokens")
    op.drop_index("ix_password_reset_tokens_user_id", table_name="password_reset_tokens")
    op.drop_table("password_reset_tokens")
