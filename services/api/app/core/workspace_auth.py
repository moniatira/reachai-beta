"""Shared workspace ownership checks for dashboard endpoints."""
from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models import Workspace
from app.models.workspace import WorkspaceOwner


async def load_workspace_owner_or_admin(
    slug: str,
    db: AsyncSession,
    x_admin_key: str | None,
    user_id: str | None,
) -> Workspace:
    """Load a workspace if the caller is an admin or an owner of that workspace."""
    settings = get_settings()
    result = await db.execute(select(Workspace).where(Workspace.slug == slug))
    workspace = result.scalar_one_or_none()
    if not workspace:
        raise HTTPException(404, "Workspace not found")

    is_admin = x_admin_key and x_admin_key == settings.admin_api_key
    if is_admin:
        return workspace

    if not user_id:
        raise HTTPException(401, "Admin key or user session required")

    owner_check = await db.execute(
        select(WorkspaceOwner).where(
            WorkspaceOwner.workspace_id == workspace.id,
            WorkspaceOwner.user_id == user_id,
        )
    )
    if not owner_check.scalar_one_or_none():
        raise HTTPException(403, "You don't have access to this workspace")

    return workspace


async def list_owned_workspaces(db: AsyncSession, user_id: str) -> list[Workspace]:
    result = await db.execute(
        select(Workspace)
        .join(WorkspaceOwner, WorkspaceOwner.workspace_id == Workspace.id)
        .where(WorkspaceOwner.user_id == user_id)
        .order_by(Workspace.created_at.desc())
    )
    return list(result.scalars().all())
