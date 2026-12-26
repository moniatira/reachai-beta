"""Workspace access rules for chat/widget traffic.

ReachAI is launching as free during early access. Trial fields still exist
on workspaces for a future paid plan, but they must not lock anyone out
while EARLY_ACCESS_FREE is enabled (the default).
"""
from __future__ import annotations

from datetime import datetime, timezone

from app.core.branding import DEMO_WORKSPACE_SLUG
from app.core.config import get_settings
from app.models.workspace import CANCELED, PAST_DUE, TRIAL, Workspace


def is_demo_workspace(workspace: Workspace | str | None) -> bool:
    """Return True when this workspace is the public marketing demo."""
    if workspace is None:
        return False
    slug = workspace if isinstance(workspace, str) else workspace.slug
    settings = get_settings()
    allowed = {
        s.strip()
        for s in (settings.demo_workspace_slugs or DEMO_WORKSPACE_SLUG).split(",")
        if s.strip()
    }
    return slug in allowed


def workspace_block_reason(workspace: Workspace) -> str | None:
    """Return a customer-facing block reason, or None if chat is allowed.

    Early access (default): never block on trial/billing status.
    Paid mode (EARLY_ACCESS_FREE=false): block canceled, past_due, and
    expired trials.
    """
    if is_demo_workspace(workspace):
        return None

    settings = get_settings()
    if settings.early_access_free:
        return None

    status = (workspace.trial_status or "").lower()
    if status == CANCELED:
        return f"{workspace.name} is not accepting bookings right now."
    if status == PAST_DUE:
        return f"{workspace.name} is not accepting bookings right now."
    if status == TRIAL and workspace.trial_ends_at is not None:
        ends = workspace.trial_ends_at
        if ends.tzinfo is None:
            ends = ends.replace(tzinfo=timezone.utc)
        if ends <= datetime.now(timezone.utc):
            return f"{workspace.name} is not accepting bookings right now."
    return None
