from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    Uuid,
    desc,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

if TYPE_CHECKING:
    from app.db.models.user import User


class MonitorStatus(StrEnum):
    pending = "pending"
    healthy = "healthy"
    late = "late"
    failed = "failed"
    paused = "paused"


class Monitor(Base):
    __tablename__ = "monitors"
    __table_args__ = (
        CheckConstraint(
            "interval_seconds >= 10 AND interval_seconds <= 2592000",
            name="interval_seconds_range",
        ),
        CheckConstraint(
            "grace_seconds >= 0 AND grace_seconds <= 604800",
            name="grace_seconds_range",
        ),
        CheckConstraint(
            "status IN ('pending', 'healthy', 'late', 'failed', 'paused')",
            name="status_valid",
        ),
        CheckConstraint(
            "(status = 'paused') = (paused_at IS NOT NULL)",
            name="paused_at_consistent",
        ),
        CheckConstraint(
            "(status = 'paused') = (next_due_at IS NULL)",
            name="next_due_at_consistent",
        ),
        CheckConstraint("char_length(btrim(name)) > 0", name="name_not_blank"),
        CheckConstraint("cardinality(allowed_source_cidrs) <= 50", name="cidr_count"),
        Index(
            "ix_monitors_due",
            "next_due_at",
            postgresql_where=text("status IN ('pending', 'healthy') AND paused_at IS NULL"),
        ),
        Index(
            "ix_monitors_user_id_created_at_id",
            "user_id",
            desc("created_at"),
            desc("id"),
        ),
        Index("ix_monitors_user_id_status", "user_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    interval_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    grace_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default=MonitorStatus.pending.value,
        server_default=text("'pending'"),
    )
    paused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    status_changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    alerts_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("true"),
    )
    allowed_source_cidrs: Mapped[list[str]] = mapped_column(
        ARRAY(Text),
        nullable=False,
        default=list,
        server_default=text("'{}'::text[]"),
    )
    heartbeat_token_hash: Mapped[bytes] = mapped_column(
        LargeBinary(32), nullable=False, unique=True
    )
    last_alert_enqueued_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    user: Mapped[User] = relationship(back_populates="monitors")
