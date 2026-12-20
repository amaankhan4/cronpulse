from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Text,
    Uuid,
    desc,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class IncidentKind(StrEnum):
    missed = "missed"
    failure = "failure"


class IncidentResolution(StrEnum):
    recovered = "recovered"
    paused = "paused"


class Incident(Base):
    __tablename__ = "incidents"
    __table_args__ = (
        CheckConstraint("kind IN ('missed', 'failure')", name="kind_valid"),
        CheckConstraint(
            "resolution IS NULL OR resolution IN ('recovered', 'paused')",
            name="resolution_valid",
        ),
        CheckConstraint(
            "(resolved_at IS NULL) = (resolution IS NULL)",
            name="resolution_consistent",
        ),
        CheckConstraint(
            "resolved_at IS NULL OR resolved_at >= opened_at",
            name="resolved_after_opened",
        ),
        Index(
            "uq_incidents_open_monitor",
            "monitor_id",
            unique=True,
            postgresql_where=text("resolved_at IS NULL"),
        ),
        Index(
            "ix_incidents_monitor_opened_id",
            "monitor_id",
            desc("opened_at"),
            desc("id"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    monitor_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("monitors.id", ondelete="CASCADE"),
        nullable=False,
    )
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolution: Mapped[str | None] = mapped_column(Text, nullable=True)
    alert_enqueued_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
