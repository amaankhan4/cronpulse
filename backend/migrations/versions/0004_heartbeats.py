"""Add executions and per-monitor heartbeat source CIDR allowlists.

Revision ID: 0004_heartbeats
Revises: 0003_monitors
Create Date: 2026-12-18
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004_heartbeats"
down_revision: str | Sequence[str] | None = "0003_monitors"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "monitors",
        sa.Column(
            "allowed_source_cidrs",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'::text[]"),
            nullable=False,
        ),
    )
    op.create_check_constraint(
        op.f("ck_monitors_cidr_count"),
        "monitors",
        "cardinality(allowed_source_cidrs) <= 50",
    )
    op.create_table(
        "executions",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("monitor_id", sa.Uuid(), nullable=False),
        sa.Column("execution_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("failure_message", sa.String(length=500), nullable=True),
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(status = 'running') = (completed_at IS NULL)",
            name=op.f("ck_executions_completed_at_consistent"),
        ),
        sa.CheckConstraint(
            "completed_at IS NULL OR completed_at >= started_at",
            name=op.f("ck_executions_completed_after_started"),
        ),
        sa.CheckConstraint(
            "duration_ms IS NULL OR duration_ms >= 0",
            name=op.f("ck_executions_duration_nonnegative"),
        ),
        sa.CheckConstraint(
            "failure_message IS NULL OR status IN ('failed', 'abandoned')",
            name=op.f("ck_executions_failure_message_status"),
        ),
        sa.CheckConstraint(
            "status IN ('running', 'succeeded', 'failed', 'abandoned')",
            name=op.f("ck_executions_status_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["monitor_id"],
            ["monitors.id"],
            name=op.f("fk_executions_monitor_id_monitors"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_executions")),
        sa.UniqueConstraint(
            "monitor_id",
            "execution_id",
            name=op.f("uq_executions_monitor_id_execution_id"),
        ),
    )
    op.create_index(
        "ix_executions_monitor_started_id",
        "executions",
        [
            "monitor_id",
            sa.literal_column("started_at DESC"),
            sa.literal_column("id DESC"),
        ],
        unique=False,
    )
    op.create_index(
        "ix_executions_running",
        "executions",
        ["monitor_id"],
        unique=False,
        postgresql_where=sa.text("status = 'running'"),
    )
    op.create_index("ix_executions_started_at", "executions", ["started_at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_executions_started_at", table_name="executions")
    op.drop_index("ix_executions_running", table_name="executions")
    op.drop_index("ix_executions_monitor_started_id", table_name="executions")
    op.drop_table("executions")
    op.drop_constraint(op.f("ck_monitors_cidr_count"), "monitors", type_="check")
    op.drop_column("monitors", "allowed_source_cidrs")
