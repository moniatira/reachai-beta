"""Public local-directory search for opted-in workspaces.

GET /v1/directory/search?zip=78701&category=plumbing

Only workspaces with directory_opt_in=True are returned, and only safe
public fields are exposed.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.core.directory import normalize_zip_code
from app.core.rate_limit import enforce_rate_limit
from app.services.directory import search_directory

router = APIRouter(prefix="/v1/directory", tags=["directory"])


@router.get("/search")
async def directory_search(
    request: Request,
    zip: str | None = Query(None, description="5-digit US zip code"),
    category: str | None = Query(None, description="Business category, e.g. plumbing"),
    limit: int = Query(25, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
):
    enforce_rate_limit(request, "directory_search")
    if zip:
        if normalize_zip_code(zip) is None:
            raise HTTPException(400, "zip must be a 5-digit US zip code")
    results = await search_directory(db, zip_code=zip, category=category, limit=limit)
    return {"results": results, "count": len(results)}
