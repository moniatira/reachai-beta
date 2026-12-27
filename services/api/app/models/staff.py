"""Staff members who take bookings inside a workspace."""
import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, JSON, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def uuid_str() -> str:
    return str(uuid.uuid4())


class StaffMember(Base):
    """A technician, stylist, provider, or other bookable person in a workspace."""

    __tablename__ = "staff_members"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_str)
    workspace_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    role: Mapped[str | None] = mapped_column(String(120), nullable=True)
    email: Mapped[str | None] = mapped_column(String(200), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(40), nullable=True)
    color: Mapped[str | None] = mapped_column(String(20), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    # Null weekly_hours means inherit workspace hours (or the default weekday grid).
    weekly_hours: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    daily_capacity_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Null/empty service_ids means the staff member can take every service.
    service_ids: Mapped[list | None] = mapped_column(JSON, nullable=True)

    calendar_provider: Mapped[str | None] = mapped_column(String(20), nullable=True)
    calendar_connection_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("calendar_connections.id", ondelete="SET NULL"),
        nullable=True,
    )
    external_calendar_id: Mapped[str | None] = mapped_column(String(200), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    workspace = relationship("Workspace", back_populates="staff_members")

    __table_args__ = (
        Index("ix_staff_members_workspace_active", "workspace_id", "is_active"),
    )
