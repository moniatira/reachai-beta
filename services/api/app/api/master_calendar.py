"""Master calendar and utilization dashboard endpoints."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.core.jwt_utils import get_current_user_id, get_current_user_optional
from app.core.workspace_auth import list_owned_workspaces, load_workspace_owner_or_admin
from app.models import Workspace
from app.services.master_calendar import aggregate_master_calendar, parse_range_bound
from app.services.utilization import utilization_for_owner, utilization_for_workspace
from sqlalchemy import select

router = APIRouter(tags=["calendar-dashboard"])


@router.get("/v1/workspaces/{slug}/master-calendar")
async def get_master_calendar(
    slug: str,
    start_date: str = Query(..., description="ISO date or datetime"),
    end_date: str = Query(..., description="ISO date or datetime"),
    staff_id: str | None = Query(None),
    db: AsyncSession = Depends(get_db),
    x_admin_key: str | None = Header(None, alias="X-Admin-Key"),
    user_id: str | None = Depends(get_current_user_optional),
):
    workspace = await load_workspace_owner_or_admin(slug, db, x_admin_key, user_id)
    try:
        start = parse_range_bound(start_date, end_of_day=False)
        end = parse_range_bound(end_date, end_of_day=True)
    except ValueError:
        raise HTTPException(400, "start_date and end_date must be ISO dates or datetimes")
    if end < start:
        raise HTTPException(400, "end_date must be on or after start_date")
    if (end - start).days > 62:
        raise HTTPException(400, "Date range cannot exceed 62 days")
    return await aggregate_master_calendar(db, workspace, start, end, staff_id=staff_id)


@router.get("/v1/workspaces/{slug}/utilization")
async def get_workspace_utilization(
    slug: str,
    start_date: str = Query(...),
    end_date: str = Query(...),
    db: AsyncSession = Depends(get_db),
    x_admin_key: str | None = Header(None, alias="X-Admin-Key"),
    user_id: str | None = Depends(get_current_user_optional),
):
    workspace = await load_workspace_owner_or_admin(slug, db, x_admin_key, user_id)
    try:
        start = parse_range_bound(start_date)
        end = parse_range_bound(end_date, end_of_day=True)
    except ValueError:
        raise HTTPException(400, "start_date and end_date must be ISO dates or datetimes")
    if (end - start).days > 62:
        raise HTTPException(400, "Date range cannot exceed 62 days")
    return await utilization_for_workspace(db, workspace, start_date, end_date)


@router.get("/v1/utilization")
async def get_owner_utilization(
    start_date: str = Query(...),
    end_date: str = Query(...),
    workspace_id: str | None = Query(None),
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_current_user_id),
):
    """Utilization across every workspace the current owner can access."""
    try:
        start = parse_range_bound(start_date)
        end = parse_range_bound(end_date, end_of_day=True)
    except ValueError:
        raise HTTPException(400, "start_date and end_date must be ISO dates or datetimes")
    if (end - start).days > 62:
        raise HTTPException(400, "Date range cannot exceed 62 days")

    owned = await list_owned_workspaces(db, user_id)
    if workspace_id:
        match = next((w for w in owned if w.id == workspace_id or w.slug == workspace_id), None)
        if not match:
            # Distinguish missing vs forbidden without leaking other tenants' slugs.
            existing = await db.execute(select(Workspace).where(Workspace.id == workspace_id))
            if existing.scalar_one_or_none() is None:
                by_slug = await db.execute(select(Workspace).where(Workspace.slug == workspace_id))
                if by_slug.scalar_one_or_none() is None:
                    raise HTTPException(404, "Workspace not found")
            raise HTTPException(403, "You don't have access to this workspace")
        return await utilization_for_workspace(db, match, start_date, end_date)

    return await utilization_for_owner(db, owned, start_date, end_date)
