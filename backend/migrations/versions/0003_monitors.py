"""Add monitors with deadlines, lifecycle state, and hashed heartbeat secrets.

Revision ID: 0003_monitors
Revises: 0002_auth
Create Date: 2026-12-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_monitors"
down_revision: str | Sequence[str] | None = "0002_auth"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "monitors",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("description", sa.String(length=1000), nullable=True),
        sa.Column("interval_seconds", sa.Integer(), nullable=False),
        sa.Column("grace_seconds", sa.Integer(), nullable=False),
        sa.Column(
            "status",
            sa.Text(),
            server_default=sa.text("'pending'"),
            nullable=False,
        ),
        sa.Column("paused_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_due_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "status_changed_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "alerts_enabled",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column("heartbeat_token_hash", sa.LargeBinary(length=32), nullable=False),
        sa.Column("last_alert_enqueued_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "grace_seconds >= 0 AND grace_seconds <= 604800",
            name=op.f("ck_monitors_grace_seconds_range"),
        ),
        sa.CheckConstraint(
            "interval_seconds >= 10 AND interval_seconds <= 2592000",
            name=op.f("ck_monitors_interval_seconds_range"),
        ),
        sa.CheckConstraint(
            "char_length(btrim(name)) > 0",
            name=op.f("ck_monitors_name_not_blank"),
        ),
        sa.CheckConstraint(
            "(status = 'paused') = (next_due_at IS NULL)",
            name=op.f("ck_monitors_next_due_at_consistent"),
        ),
        sa.CheckConstraint(
            "(status = 'paused') = (paused_at IS NOT NULL)",
            name=op.f("ck_monitors_paused_at_consistent"),
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'healthy', 'late', 'failed', 'paused')",
            name=op.f("ck_monitors_status_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_monitors_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_monitors")),
        sa.UniqueConstraint(
            "heartbeat_token_hash",
            name=op.f("uq_monitors_heartbeat_token_hash"),
        ),
    )
    op.create_index(
        "ix_monitors_due",
        "monitors",
        ["next_due_at"],
        unique=False,
        postgresql_where=sa.text("status IN ('pending', 'healthy') AND paused_at IS NULL"),
    )
    op.create_index(
        "ix_monitors_user_id_created_at_id",
        "monitors",
        [
            "user_id",
            sa.literal_column("created_at DESC"),
            sa.literal_column("id DESC"),
        ],
        unique=False,
    )
    op.create_index(
        "ix_monitors_user_id_status",
        "monitors",
        ["user_id", "status"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_monitors_user_id_status", table_name="monitors")
    op.drop_index("ix_monitors_user_id_created_at_id", table_name="monitors")
    op.drop_index("ix_monitors_due", table_name="monitors")
    op.drop_table("monitors")
