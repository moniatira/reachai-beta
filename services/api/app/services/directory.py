"""Public directory search over opted-in workspaces."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.directory import normalize_category, normalize_zip_code
from app.models import Workspace
from app.services.staff_scheduling import next_open_slot_for_workspace


async def search_directory(
    db: AsyncSession,
    zip_code: str | None = None,
    category: str | None = None,
    limit: int = 25,
) -> list[dict]:
    zip_norm = normalize_zip_code(zip_code) if zip_code else None
    category_norm = normalize_category(category)

    result = await db.execute(
        select(Workspace).where(
            Workspace.directory_opt_in.is_(True),
            Workspace.active.is_(True),
            Workspace.whitelisted.is_(True),
        )
    )
    matches: list[dict] = []
    for workspace in result.scalars().all():
        if category_norm and (workspace.business_category or "").lower() != category_norm:
            continue
        zips = workspace.service_zip_codes or []
        if zip_norm and zip_norm not in zips:
            continue
        next_slot = await next_open_slot_for_workspace(db, workspace)
        matches.append(
            {
                "workspace_slug": workspace.slug,
                "business_name": workspace.name,
                "business_category": workspace.business_category,
                "service_zip_codes": zips,
                "next_open_slot": next_slot,
            }
        )
        if len(matches) >= limit:
            break
    return matches
