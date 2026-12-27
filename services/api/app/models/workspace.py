"""SQLAlchemy ORM models for the ReachAI beta — Day 2.5 update.

Adds extracted_business_info JSON column for storing the structured
business knowledge extracted from the SMB's website.
"""
import uuid
from datetime import datetime, timezone
from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def uuid_str() -> str:
    return str(uuid.uuid4())


# trial_status: pending | trial | active | past_due | canceled
PENDING = "pending"
TRIAL = "trial"
ACTIVE = "active"
PAST_DUE = "past_due"
CANCELED = "canceled"

# onboarding_step: not_started | business | calendar | assistant | complete
NOT_STARTED = "not_started"
BUSINESS = "business"
CALENDAR = "calendar"
ASSISTANT = "assistant"
COMPLETE = "complete"


class Workspace(Base):
    __tablename__ = "workspaces"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_str)
    slug: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(200))
    industry: Mapped[str | None] = mapped_column(String(80), nullable=True)
    website_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    owner_email: Mapped[str] = mapped_column(String(200))

    owner_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )

    assistant_name: Mapped[str] = mapped_column(String(80), default="Sarah")
    greeting: Mapped[str] = mapped_column(
        Text,
        default="Hi! I'm Sarah, the booking assistant. How can I help today?",
    )
    tone: Mapped[str] = mapped_column(String(40), default="warm")

    brand_primary: Mapped[str] = mapped_column(String(20), default="#175A74")
    logo_url: Mapped[str | None] = mapped_column(String(500), nullable=True)

    whitelisted: Mapped[bool] = mapped_column(Boolean, default=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True)

    onboarding_step: Mapped[str] = mapped_column(String(20), default=NOT_STARTED)
    trial_status: Mapped[str] = mapped_column(String(20), default=PENDING)
    trial_ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # NEW in Day 2.5 — structured business knowledge extracted from website
    extracted_business_info: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    # Dashboard service overrides — name/description/price edits stored per service_id key
    services_config: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    # NEW in Day 3 — which calendar provider is active for this workspace
    primary_calendar_provider: Mapped[str | None] = mapped_column(String(20), nullable=True)

    # Multi-staff routing and workspace-level schedule defaults
    booking_routing: Mapped[str] = mapped_column(String(20), default="least_booked")
    weekly_hours: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    timezone: Mapped[str | None] = mapped_column(String(64), nullable=True)
    master_calendar_connection_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    master_external_calendar_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    last_assigned_staff_id: Mapped[str | None] = mapped_column(String(36), nullable=True)

    # Local directory / zip-code discovery (opt-in; existing workspaces stay private)
    business_category: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)
    service_zip_codes: Mapped[list | None] = mapped_column(JSON, nullable=True)
    service_radius_miles: Mapped[int | None] = mapped_column(Integer, nullable=True)
    directory_opt_in: Mapped[bool] = mapped_column(Boolean, default=False)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    calendly_token: Mapped["CalendlyToken | None"] = relationship(
        back_populates="workspace", uselist=False, cascade="all, delete-orphan"
    )
    sessions: Mapped[list["ChatSession"]] = relationship(
        back_populates="workspace", cascade="all, delete-orphan"
    )
    bookings: Mapped[list["Booking"]] = relationship(
        back_populates="workspace", cascade="all, delete-orphan"
    )
    owners: Mapped[list["WorkspaceOwner"]] = relationship(
        back_populates="workspace", cascade="all, delete-orphan"
    )
    knowledge_docs: Mapped[list["KnowledgeDocument"]] = relationship(
        back_populates="workspace", cascade="all, delete-orphan"
    )
    staff_members: Mapped[list["StaffMember"]] = relationship(
        "StaffMember", back_populates="workspace", cascade="all, delete-orphan"
    )


class WorkspaceOwner(Base):
    __tablename__ = "workspace_owners"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_str)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    workspace_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[str] = mapped_column(String(20), default="owner")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    workspace: Mapped[Workspace] = relationship(back_populates="owners")

    __table_args__ = (UniqueConstraint("user_id", "workspace_id", name="uq_owner_user_workspace"),)


class CalendlyToken(Base):
    __tablename__ = "calendly_tokens"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_str)
    workspace_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("workspaces.id", ondelete="CASCADE"), unique=True
    )

    access_token_enc: Mapped[str] = mapped_column(Text)
    refresh_token_enc: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    calendly_user_uri: Mapped[str] = mapped_column(String(500))
    calendly_email: Mapped[str | None] = mapped_column(String(200), nullable=True)
    scheduling_url: Mapped[str | None] = mapped_column(String(500), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    workspace: Mapped[Workspace] = relationship(back_populates="calendly_token")


class ChatSession(Base):
    __tablename__ = "chat_sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_str)
    workspace_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("workspaces.id", ondelete="CASCADE")
    )
    channel: Mapped[str] = mapped_column(String(20), default="chat")

    messages: Mapped[list] = mapped_column(JSON, default=list)
    customer_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    customer_email: Mapped[str | None] = mapped_column(String(200), nullable=True)
    customer_phone: Mapped[str | None] = mapped_column(String(40), nullable=True)

    booked: Mapped[bool] = mapped_column(Boolean, default=False)
    ended: Mapped[bool] = mapped_column(Boolean, default=False)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    workspace: Mapped[Workspace] = relationship(back_populates="sessions")

    __table_args__ = (Index("ix_chat_sessions_workspace_created", "workspace_id", "created_at"),)


class Booking(Base):
    __tablename__ = "bookings"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_str)
    workspace_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("workspaces.id", ondelete="CASCADE")
    )
    session_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    channel: Mapped[str] = mapped_column(String(20), default="chat")

    customer_name: Mapped[str] = mapped_column(String(200))
    customer_email: Mapped[str] = mapped_column(String(200))
    customer_phone: Mapped[str | None] = mapped_column(String(40), nullable=True)

    event_type_uri: Mapped[str] = mapped_column(String(500))
    event_uri: Mapped[str | None] = mapped_column(String(500), nullable=True)
    scheduled_for: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    duration_minutes: Mapped[int] = mapped_column(Integer)
    service_name: Mapped[str] = mapped_column(String(200))

    # Multi-staff: which staff member and which calendar connection handled this booking
    staff_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    calendar_connection_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    staff_member_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("staff_members.id", ondelete="SET NULL"), nullable=True, index=True
    )
    status: Mapped[str] = mapped_column(String(20), default="confirmed")
    master_event_uri: Mapped[str | None] = mapped_column(String(500), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    workspace: Mapped[Workspace] = relationship(back_populates="bookings")

    __table_args__ = (Index("ix_bookings_workspace_scheduled", "workspace_id", "scheduled_for"),)


class KnowledgeDocument(Base):
    __tablename__ = "knowledge_documents"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_str)
    workspace_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    source_type: Mapped[str] = mapped_column(String(20))  # 'pdf' | 'url' | 'text'
    source_name: Mapped[str] = mapped_column(String(500))
    content: Mapped[str] = mapped_column(Text)
    char_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    workspace: Mapped["Workspace"] = relationship(back_populates="knowledge_docs")
