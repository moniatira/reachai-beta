"""Authenticated calendar OAuth connect helpers.

Browser navigations cannot send Authorization headers, so connect URLs may
carry a short-lived signed ticket issued to a workspace owner or admin.
The OAuth state nonce is also bound to an HttpOnly cookie and consumed once.
"""
from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlencode

from fastapi import HTTPException, Request, Response
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_auth import admin_key_matches
from app.core.config import get_settings
from app.core.jwt_utils import get_current_user_optional
from app.models import Workspace
from app.models.workspace import WorkspaceOwner

CONNECT_TICKET_MAX_AGE = 60 * 60 * 24  # 24 hours
OAUTH_STATE_MAX_AGE = 600
NONCE_COOKIE = "reachai_oauth_nonce"
_used_nonces: dict[str, datetime] = {}


def _ticket_serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(get_settings().session_secret_key, salt="oauth-connect-ticket")


def _state_serializer(provider: str) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(get_settings().session_secret_key, salt=f"{provider}-oauth")


def issue_connect_ticket(*, slug: str, provider: str, user_id: str | None) -> str:
    return _ticket_serializer().dumps(
        {
            "slug": slug,
            "provider": provider,
            "user_id": user_id or "admin",
            "nonce": secrets.token_urlsafe(12),
        }
    )


def build_connect_url(
    *,
    api_base: str,
    provider: str,
    slug: str,
    user_id: str | None,
    extra: dict[str, str] | None = None,
) -> str:
    params = {"ticket": issue_connect_ticket(slug=slug, provider=provider, user_id=user_id)}
    if extra:
        params.update({k: v for k, v in extra.items() if v})
    return f"{api_base}/v1/{provider}/connect/{slug}?{urlencode(params)}"


def _purge_nonces() -> None:
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=OAUTH_STATE_MAX_AGE + 60)
    expired = [nonce for nonce, seen in _used_nonces.items() if seen < cutoff]
    for nonce in expired:
        _used_nonces.pop(nonce, None)


def consume_nonce(nonce: str) -> None:
    _purge_nonces()
    if not nonce or nonce in _used_nonces:
        raise HTTPException(400, "Invalid or expired authorization state")
    _used_nonces[nonce] = datetime.now(timezone.utc)


def mint_oauth_state(provider: str, payload: dict[str, Any]) -> tuple[str, str]:
    nonce = secrets.token_urlsafe(16)
    state = _state_serializer(provider).dumps({**payload, "nonce": nonce})
    return state, nonce


def load_oauth_state(provider: str, state: str, request: Request) -> dict[str, Any]:
    try:
        data = _state_serializer(provider).loads(state, max_age=OAUTH_STATE_MAX_AGE)
    except (BadSignature, SignatureExpired):
        raise HTTPException(400, "Invalid or expired authorization state")
    nonce = data.get("nonce")
    cookie_nonce = request.cookies.get(NONCE_COOKIE)
    if not nonce or not cookie_nonce or not secrets.compare_digest(str(nonce), str(cookie_nonce)):
        raise HTTPException(400, "Invalid or expired authorization state")
    consume_nonce(str(nonce))
    return data


def set_nonce_cookie(response: Response, nonce: str) -> None:
    settings = get_settings()
    response.set_cookie(
        NONCE_COOKIE,
        nonce,
        max_age=OAUTH_STATE_MAX_AGE,
        httponly=True,
        secure=settings.environment == "production",
        samesite="lax",
        path="/",
    )


def clear_nonce_cookie(response: Response) -> None:
    response.delete_cookie(NONCE_COOKIE, path="/")


async def load_workspace_for_connect(
    *,
    slug: str,
    provider: str,
    request: Request,
    db: AsyncSession,
    ticket: str | None,
    x_admin_key: str | None,
) -> Workspace:
    result = await db.execute(select(Workspace).where(Workspace.slug == slug))
    workspace = result.scalar_one_or_none()
    if not workspace:
        raise HTTPException(404, "Workspace not found")

    if admin_key_matches(x_admin_key):
        return workspace

    authorization = request.headers.get("authorization")
    user_id = get_current_user_optional(authorization)
    if user_id:
        owner = await db.execute(
            select(WorkspaceOwner).where(
                WorkspaceOwner.workspace_id == workspace.id,
                WorkspaceOwner.user_id == user_id,
            )
        )
        if owner.scalar_one_or_none():
            return workspace
        raise HTTPException(403, "You don't have access to this workspace")

    if ticket:
        try:
            data = _ticket_serializer().loads(ticket, max_age=CONNECT_TICKET_MAX_AGE)
        except (BadSignature, SignatureExpired):
            raise HTTPException(401, "Invalid or expired connect ticket")
        if data.get("slug") != slug or data.get("provider") != provider:
            raise HTTPException(401, "Invalid or expired connect ticket")
        ticket_user = data.get("user_id")
        if ticket_user and ticket_user != "admin":
            owner = await db.execute(
                select(WorkspaceOwner).where(
                    WorkspaceOwner.workspace_id == workspace.id,
                    WorkspaceOwner.user_id == ticket_user,
                )
            )
            if not owner.scalar_one_or_none():
                raise HTTPException(403, "You don't have access to this workspace")
        return workspace

    raise HTTPException(401, "Admin key, user session, or connect ticket required")
