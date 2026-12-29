"""Staff CRUD and calendar linkage for a workspace.

GET    /v1/workspaces/{slug}/staff
POST   /v1/workspaces/{slug}/staff
GET    /v1/workspaces/{slug}/staff/{staff_id}
PATCH  /v1/workspaces/{slug}/staff/{staff_id}
DELETE /v1/workspaces/{slug}/staff/{staff_id}
POST   /v1/workspaces/{slug}/staff/{staff_id}/calendar
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db import get_db
from app.core.jwt_utils import get_current_user_optional
from app.core.oauth_connect import build_connect_url
from app.core.workspace_auth import load_workspace_owner_or_admin
from app.models.calendar_connection import CalendarConnection
from app.models.staff import StaffMember
from app.services.staff_hours import derived_daily_capacity_minutes
from app.services.staff_scheduling import staff_public_dict

router = APIRouter(prefix="/v1/workspaces", tags=["staff"])

ALLOWED_CALENDAR_PROVIDERS = {"google", "outlook", "calendly", "internal"}


class StaffCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    role: str | None = Field(None, max_length=120)
    email: EmailStr | None = None
    phone: str | None = Field(None, max_length=40)
    color: str | None = Field(None, max_length=20)
    is_active: bool = True
    weekly_hours: dict | None = None
    daily_capacity_minutes: int | None = Field(None, ge=0)
    service_ids: list[str] | None = None
    calendar_provider: str | None = "internal"
    calendar_connection_id: str | None = None
    external_calendar_id: str | None = None


class StaffUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=200)
    role: str | None = Field(None, max_length=120)
    email: EmailStr | None = None
    phone: str | None = Field(None, max_length=40)
    color: str | None = Field(None, max_length=20)
    is_active: bool | None = None
    weekly_hours: dict | None = None
    daily_capacity_minutes: int | None = Field(None, ge=0)
    service_ids: list[str] | None = None
    calendar_provider: str | None = None
    calendar_connection_id: str | None = None
    external_calendar_id: str | None = None


class StaffCalendarLink(BaseModel):
    provider: str = Field(..., description="google | outlook | calendly | internal")
    calendar_connection_id: str | None = None
    external_calendar_id: str | None = None


async def _load_staff(db: AsyncSession, workspace_id: str, staff_id: str) -> StaffMember:
    staff = await db.get(StaffMember, staff_id)
    if not staff or staff.workspace_id != workspace_id:
        raise HTTPException(404, "Staff member not found")
    return staff


@router.get("/{slug}/staff")
async def list_staff(
    slug: str,
    db: AsyncSession = Depends(get_db),
    x_admin_key: str | None = Header(None, alias="X-Admin-Key"),
    user_id: str | None = Depends(get_current_user_optional),
):
    workspace = await load_workspace_owner_or_admin(slug, db, x_admin_key, user_id)
    result = await db.execute(
        select(StaffMember)
        .where(StaffMember.workspace_id == workspace.id)
        .order_by(StaffMember.created_at.asc())
    )
    return [staff_public_dict(s, workspace) for s in result.scalars().all()]


@router.post("/{slug}/staff")
async def create_staff(
    slug: str,
    payload: StaffCreate,
    db: AsyncSession = Depends(get_db),
    x_admin_key: str | None = Header(None, alias="X-Admin-Key"),
    user_id: str | None = Depends(get_current_user_optional),
):
    workspace = await load_workspace_owner_or_admin(slug, db, x_admin_key, user_id)
    provider = (payload.calendar_provider or "internal").lower()
    if provider not in ALLOWED_CALENDAR_PROVIDERS:
        raise HTTPException(400, f"calendar_provider must be one of {sorted(ALLOWED_CALENDAR_PROVIDERS)}")

    if payload.calendar_connection_id:
        conn = await db.get(CalendarConnection, payload.calendar_connection_id)
        if not conn or conn.workspace_id != workspace.id:
            raise HTTPException(400, "calendar_connection_id is not in this workspace")

    staff = StaffMember(
        workspace_id=workspace.id,
        name=payload.name.strip(),
        role=payload.role,
        email=str(payload.email) if payload.email else None,
        phone=payload.phone,
        color=payload.color,
        is_active=payload.is_active,
        weekly_hours=payload.weekly_hours,
        daily_capacity_minutes=payload.daily_capacity_minutes,
        service_ids=payload.service_ids,
        calendar_provider=provider,
        calendar_connection_id=payload.calendar_connection_id,
        external_calendar_id=payload.external_calendar_id,
    )
    if staff.daily_capacity_minutes is None:
        staff.daily_capacity_minutes = derived_daily_capacity_minutes(staff, workspace)
    db.add(staff)
    await db.flush()

    if payload.calendar_connection_id:
        conn = await db.get(CalendarConnection, payload.calendar_connection_id)
        if conn:
            conn.staff_member_id = staff.id
            conn.staff_name = staff.name
            if payload.external_calendar_id:
                conn.external_calendar_id = payload.external_calendar_id

    await db.commit()
    await db.refresh(staff)
    return staff_public_dict(staff, workspace)


@router.get("/{slug}/staff/{staff_id}")
async def get_staff(
    slug: str,
    staff_id: str,
    db: AsyncSession = Depends(get_db),
    x_admin_key: str | None = Header(None, alias="X-Admin-Key"),
    user_id: str | None = Depends(get_current_user_optional),
):
    workspace = await load_workspace_owner_or_admin(slug, db, x_admin_key, user_id)
    staff = await _load_staff(db, workspace.id, staff_id)
    return staff_public_dict(staff, workspace)


@router.patch("/{slug}/staff/{staff_id}")
async def update_staff(
    slug: str,
    staff_id: str,
    payload: StaffUpdate,
    db: AsyncSession = Depends(get_db),
    x_admin_key: str | None = Header(None, alias="X-Admin-Key"),
    user_id: str | None = Depends(get_current_user_optional),
):
    workspace = await load_workspace_owner_or_admin(slug, db, x_admin_key, user_id)
    staff = await _load_staff(db, workspace.id, staff_id)

    data = payload.model_dump(exclude_unset=True)
    if "calendar_provider" in data and data["calendar_provider"]:
        provider = data["calendar_provider"].lower()
        if provider not in ALLOWED_CALENDAR_PROVIDERS:
            raise HTTPException(400, f"calendar_provider must be one of {sorted(ALLOWED_CALENDAR_PROVIDERS)}")
        data["calendar_provider"] = provider
    if "email" in data and data["email"] is not None:
        data["email"] = str(data["email"])
    if "calendar_connection_id" in data and data["calendar_connection_id"]:
        conn = await db.get(CalendarConnection, data["calendar_connection_id"])
        if not conn or conn.workspace_id != workspace.id:
            raise HTTPException(400, "calendar_connection_id is not in this workspace")
        conn.staff_member_id = staff.id
        conn.staff_name = data.get("name") or staff.name

    for key, value in data.items():
        setattr(staff, key, value)

    await db.commit()
    await db.refresh(staff)
    return staff_public_dict(staff, workspace)


@router.delete("/{slug}/staff/{staff_id}")
async def delete_staff(
    slug: str,
    staff_id: str,
    db: AsyncSession = Depends(get_db),
    x_admin_key: str | None = Header(None, alias="X-Admin-Key"),
    user_id: str | None = Depends(get_current_user_optional),
):
    workspace = await load_workspace_owner_or_admin(slug, db, x_admin_key, user_id)
    staff = await _load_staff(db, workspace.id, staff_id)
    await db.delete(staff)
    await db.commit()
    return {"ok": True, "deleted": staff_id}


@router.post("/{slug}/staff/{staff_id}/calendar")
async def link_staff_calendar(
    slug: str,
    staff_id: str,
    payload: StaffCalendarLink,
    db: AsyncSession = Depends(get_db),
    x_admin_key: str | None = Header(None, alias="X-Admin-Key"),
    user_id: str | None = Depends(get_current_user_optional),
):
    """Attach an internal calendar or an existing OAuth connection to a staff member.

    For Google/Outlook, the dashboard can also send the owner through
    `/v1/google/connect/{slug}?staff_id=...` (or Outlook) to create the connection.
    """
    workspace = await load_workspace_owner_or_admin(slug, db, x_admin_key, user_id)
    staff = await _load_staff(db, workspace.id, staff_id)
    provider = payload.provider.lower()
    if provider not in ALLOWED_CALENDAR_PROVIDERS:
        raise HTTPException(400, f"provider must be one of {sorted(ALLOWED_CALENDAR_PROVIDERS)}")

    staff.calendar_provider = provider
    staff.external_calendar_id = payload.external_calendar_id

    if provider == "internal":
        staff.calendar_connection_id = None
    elif payload.calendar_connection_id:
        conn = await db.get(CalendarConnection, payload.calendar_connection_id)
        if not conn or conn.workspace_id != workspace.id:
            raise HTTPException(400, "calendar_connection_id is not in this workspace")
        if conn.provider != provider:
            raise HTTPException(400, "calendar_connection_id provider does not match")
        staff.calendar_connection_id = conn.id
        conn.staff_member_id = staff.id
        conn.staff_name = staff.name
        if payload.external_calendar_id:
            conn.external_calendar_id = payload.external_calendar_id
    else:
        settings = get_settings()
        api_base = settings.calendly_redirect_uri.rsplit("/v1/", 1)[0]
        extra = {"staff_id": staff.id, "staff_name": staff.name}
        connect_urls = {
            "google": build_connect_url(
                api_base=api_base, provider="google", slug=slug, user_id=user_id, extra=extra
            ),
            "outlook": build_connect_url(
                api_base=api_base, provider="outlook", slug=slug, user_id=user_id, extra=extra
            ),
            "calendly": build_connect_url(
                api_base=api_base, provider="calendly", slug=slug, user_id=user_id
            ),
        }
        await db.commit()
        await db.refresh(staff)
        body = staff_public_dict(staff, workspace)
        body["connect_url"] = connect_urls.get(provider)
        body["needs_oauth"] = True
        return body

    await db.commit()
    await db.refresh(staff)
    return staff_public_dict(staff, workspace)
