"""Baseline migration.

Revision ID: 0001_baseline
Revises:
Create Date: 2026-12-16
"""

from collections.abc import Sequence

revision: str = "0001_baseline"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Establish the migration chain before domain tables are introduced."""


def downgrade() -> None:
    """Return to an empty schema."""
