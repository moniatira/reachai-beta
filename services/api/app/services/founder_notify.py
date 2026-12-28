"""Fire-and-forget founder alerts for new workspace signups.

Alerts are skipped unless FOUNDER_NOTIFY_EMAIL and RESEND_API_KEY are both set.
Any Resend or configuration error is logged and never raised to the caller.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from fastapi import BackgroundTasks

from app.core.config import get_settings
from app.services.email_templates import founder_signup_email
from app.services.resend_client import send_email

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SignupAlert:
    workspace_name: str
    slug: str
    owner_email: str | None
    business_category: str | None
    service_zip_codes: list[Any] | None
    directory_opt_in: bool
    signed_up_at: str


def snapshot_signup_alert(workspace: Any) -> SignupAlert:
    created = getattr(workspace, "created_at", None) or datetime.now(timezone.utc)
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    signed_up_at = created.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    zips = getattr(workspace, "service_zip_codes", None)
    return SignupAlert(
        workspace_name=workspace.name,
        slug=workspace.slug,
        owner_email=getattr(workspace, "owner_email", None) or None,
        business_category=getattr(workspace, "business_category", None),
        service_zip_codes=list(zips) if zips else None,
        directory_opt_in=bool(getattr(workspace, "directory_opt_in", False)),
        signed_up_at=signed_up_at,
    )


async def send_founder_signup_alert(alert: SignupAlert) -> None:
    """Send the founder email. Never raises."""
    try:
        settings = get_settings()
        if not settings.founder_notify_email or not settings.resend_api_key:
            logger.debug("Founder signup alert skipped — notify email or Resend key unset")
            return
        subject, html, text = founder_signup_email(
            workspace_name=alert.workspace_name,
            slug=alert.slug,
            owner_email=alert.owner_email,
            business_category=alert.business_category,
            service_zip_codes=alert.service_zip_codes,
            directory_opt_in=alert.directory_opt_in,
            signed_up_at=alert.signed_up_at,
        )
        await send_email(
            to=settings.founder_notify_email,
            subject=subject,
            html=html,
            text=text,
        )
        logger.info("Founder signup alert sent for workspace %s", alert.slug)
    except Exception:
        logger.exception("Founder signup alert failed for workspace %s", alert.slug)


def enqueue_founder_signup_alert(background_tasks: BackgroundTasks, workspace: Any) -> None:
    """Queue a signup alert after the response is sent. Never raises."""
    try:
        settings = get_settings()
        if not settings.founder_notify_email or not settings.resend_api_key:
            return
        background_tasks.add_task(send_founder_signup_alert, snapshot_signup_alert(workspace))
    except Exception:
        logger.exception("Could not queue founder signup alert")
