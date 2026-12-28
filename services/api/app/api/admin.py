"""Founder/admin overview endpoints.

GET /v1/admin/overview requires X-Admin-API-Key matching ADMIN_API_KEY.
The default placeholder key is rejected so the route stays closed until a
real secret is configured.
"""
from __future__ import annotations

import hmac
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db import get_db
from app.models import Booking, ChatSession, StaffMember, Workspace

router = APIRouter(prefix="/v1/admin", tags=["admin"])

_INSECURE_ADMIN_KEYS = {"", "change-me-in-production"}


class OverviewTotals(BaseModel):
    workspaces: int
    signups_last_24h: int
    signups_last_7d: int
    staff_members: int
    bookings: int
    chat_sessions: int
    chat_messages: int
    directory_opt_in_workspaces: int


class RecentWorkspace(BaseModel):
    slug: str
    business_name: str
    owner_email: str | None
    business_category: str | None
    service_zip_codes: list[str] | None
    directory_opt_in: bool
    staff_count: int
    bookings_count: int
    created_at: str


class AdminOverview(BaseModel):
    totals: OverviewTotals
    recent_workspaces: list[RecentWorkspace]


def require_founder_admin(
    x_admin_api_key: str | None = Header(None, alias="X-Admin-API-Key"),
) -> None:
    """Reject missing, mismatched, empty, or placeholder admin keys."""
    settings = get_settings()
    configured = settings.admin_api_key or ""
    if configured in _INSECURE_ADMIN_KEYS:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin API key is not configured",
        )
    if not x_admin_api_key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing admin API key",
        )
    try:
        matched = hmac.compare_digest(
            x_admin_api_key.encode("utf-8"),
            configured.encode("utf-8"),
        )
    except (TypeError, ValueError):
        matched = False
    if not matched:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid admin API key",
        )


def _iso(dt: datetime | None) -> str:
    if dt is None:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


@router.get("/overview", response_model=AdminOverview, dependencies=[Depends(require_founder_admin)])
async def admin_overview(db: AsyncSession = Depends(get_db)) -> AdminOverview:
    now = datetime.now(timezone.utc)
    day_ago = now - timedelta(hours=24)
    week_ago = now - timedelta(days=7)

    workspaces = (await db.execute(select(func.count()).select_from(Workspace))).scalar() or 0
    signups_last_24h = (
        await db.execute(
            select(func.count()).select_from(Workspace).where(Workspace.created_at >= day_ago)
        )
    ).scalar() or 0
    signups_last_7d = (
        await db.execute(
            select(func.count()).select_from(Workspace).where(Workspace.created_at >= week_ago)
        )
    ).scalar() or 0
    staff_members = (await db.execute(select(func.count()).select_from(StaffMember))).scalar() or 0
    bookings = (await db.execute(select(func.count()).select_from(Booking))).scalar() or 0
    chat_sessions = (await db.execute(select(func.count()).select_from(ChatSession))).scalar() or 0
    directory_opt_in_workspaces = (
        await db.execute(
            select(func.count()).select_from(Workspace).where(Workspace.directory_opt_in.is_(True))
        )
    ).scalar() or 0

    message_rows = (await db.execute(select(ChatSession.messages))).scalars().all()
    chat_messages = sum(len(messages or []) for messages in message_rows)

    recent = (
        await db.execute(select(Workspace).order_by(Workspace.created_at.desc()).limit(25))
    ).scalars().all()
    recent_ids = [workspace.id for workspace in recent]

    staff_counts: dict[str, int] = {}
    booking_counts: dict[str, int] = {}
    if recent_ids:
        staff_counts = {
            workspace_id: count
            for workspace_id, count in (
                await db.execute(
                    select(StaffMember.workspace_id, func.count())
                    .where(StaffMember.workspace_id.in_(recent_ids))
                    .group_by(StaffMember.workspace_id)
                )
            ).all()
        }
        booking_counts = {
            workspace_id: count
            for workspace_id, count in (
                await db.execute(
                    select(Booking.workspace_id, func.count())
                    .where(Booking.workspace_id.in_(recent_ids))
                    .group_by(Booking.workspace_id)
                )
            ).all()
        }

    return AdminOverview(
        totals=OverviewTotals(
            workspaces=workspaces,
            signups_last_24h=signups_last_24h,
            signups_last_7d=signups_last_7d,
            staff_members=staff_members,
            bookings=bookings,
            chat_sessions=chat_sessions,
            chat_messages=chat_messages,
            directory_opt_in_workspaces=directory_opt_in_workspaces,
        ),
        recent_workspaces=[
            RecentWorkspace(
                slug=workspace.slug,
                business_name=workspace.name,
                owner_email=workspace.owner_email or None,
                business_category=workspace.business_category,
                service_zip_codes=workspace.service_zip_codes,
                directory_opt_in=bool(workspace.directory_opt_in),
                staff_count=int(staff_counts.get(workspace.id, 0)),
                bookings_count=int(booking_counts.get(workspace.id, 0)),
                created_at=_iso(workspace.created_at),
            )
            for workspace in recent
        ],
    )
