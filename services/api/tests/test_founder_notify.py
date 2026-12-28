"""Founder signup alert emails and protected admin overview."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

from app.core.config import get_settings
from app.core.db import SessionLocal
from app.core.jwt_utils import create_session_token
from app.models import Booking, ChatSession, StaffMember, Workspace
from app.models.user import User
from app.services.resend_client import EmailError


def _uid() -> str:
    return uuid.uuid4().hex[:10]


def run(client, async_fn, *args, **kwargs):
    async def _inner():
        return await async_fn(*args, **kwargs)

    return client.portal.call(_inner)


async def _owner_headers() -> dict:
    email = f"founder-{_uid()}@example.com"
    async with SessionLocal() as db:
        user = User(email=email, is_active=True)
        db.add(user)
        await db.commit()
        await db.refresh(user)
        token = create_session_token(user.id, user.email)
    return {"Authorization": f"Bearer {token}"}, email


def _enable_founder_alerts(monkeypatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "founder_notify_email", "founder@reachai.test")
    monkeypatch.setattr(settings, "resend_api_key", "re_test_key")


def test_founder_alert_sent_on_workspace_create(client, monkeypatch):
    _enable_founder_alerts(monkeypatch)
    send_email = AsyncMock(return_value={"id": "msg_123"})
    monkeypatch.setattr("app.services.founder_notify.send_email", send_email)

    slug = f"alert-{_uid()}"
    created = client.post(
        "/v1/workspaces",
        json={
            "slug": slug,
            "name": "Alert Plumbing",
            "owner_email": "owner@example.com",
            "business_category": "plumbing",
            "service_zip_codes": ["78701", "78702"],
            "directory_opt_in": True,
        },
        headers={"X-Admin-Key": "test-admin-key"},
    )
    assert created.status_code == 200, created.text
    send_email.assert_awaited_once()
    kwargs = send_email.await_args.kwargs
    assert kwargs["to"] == "founder@reachai.test"
    assert "Alert Plumbing" in kwargs["subject"]
    body = kwargs["html"] + kwargs["text"]
    assert slug in body
    assert "owner@example.com" in body
    assert "plumbing" in body
    assert "78701" in body
    assert "yes" in body.lower()
    assert "UTC" in body


def test_founder_alert_sent_on_onboarding_start(client, monkeypatch):
    _enable_founder_alerts(monkeypatch)
    send_email = AsyncMock(return_value={"id": "msg_456"})
    monkeypatch.setattr("app.services.founder_notify.send_email", send_email)

    headers, email = run(client, _owner_headers)
    started = client.post(
        "/v1/onboarding/start",
        json={
            "business_name": "North Loop HVAC",
            "business_category": "hvac",
            "service_zip_codes": ["78705"],
            "directory_opt_in": True,
        },
        headers=headers,
    )
    assert started.status_code == 200, started.text
    send_email.assert_awaited_once()
    kwargs = send_email.await_args.kwargs
    body = kwargs["html"] + kwargs["text"]
    assert "North Loop HVAC" in body
    assert started.json()["slug"] in body
    assert email in body
    assert "hvac" in body
    assert "78705" in body


def test_founder_alert_skipped_when_unset(client, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "founder_notify_email", "")
    monkeypatch.setattr(settings, "resend_api_key", "")
    send_email = AsyncMock(return_value={"id": "should-not-send"})
    monkeypatch.setattr("app.services.founder_notify.send_email", send_email)

    slug = f"skip-{_uid()}"
    created = client.post(
        "/v1/workspaces",
        json={"slug": slug, "name": "Skip Shop", "owner_email": "skip@example.com"},
        headers={"X-Admin-Key": "test-admin-key"},
    )
    assert created.status_code == 200, created.text
    send_email.assert_not_called()


def test_founder_alert_skipped_when_only_email_set(client, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "founder_notify_email", "founder@reachai.test")
    monkeypatch.setattr(settings, "resend_api_key", "")
    send_email = AsyncMock(return_value={"id": "should-not-send"})
    monkeypatch.setattr("app.services.founder_notify.send_email", send_email)

    created = client.post(
        "/v1/workspaces",
        json={"slug": f"partial-{_uid()}", "name": "Partial Shop", "owner_email": "p@example.com"},
        headers={"X-Admin-Key": "test-admin-key"},
    )
    assert created.status_code == 200, created.text
    send_email.assert_not_called()


def test_founder_alert_resend_error_does_not_fail_signup(client, monkeypatch):
    _enable_founder_alerts(monkeypatch)
    send_email = AsyncMock(side_effect=EmailError("Resend down"))
    monkeypatch.setattr("app.services.founder_notify.send_email", send_email)

    slug = f"resilient-{_uid()}"
    created = client.post(
        "/v1/workspaces",
        json={"slug": slug, "name": "Resilient Shop", "owner_email": "ok@example.com"},
        headers={"X-Admin-Key": "test-admin-key"},
    )
    assert created.status_code == 200, created.text
    assert created.json()["slug"] == slug
    send_email.assert_awaited_once()

    fetched = client.get(f"/v1/workspaces/{slug}", headers={"X-Admin-Key": "test-admin-key"})
    assert fetched.status_code == 200
    assert fetched.json()["name"] == "Resilient Shop"


def test_admin_overview_rejects_missing_and_invalid_key(client):
    missing = client.get("/v1/admin/overview")
    assert missing.status_code == 401

    invalid = client.get("/v1/admin/overview", headers={"X-Admin-API-Key": "wrong-key"})
    assert invalid.status_code == 403

    legacy = client.get("/v1/admin/overview", headers={"X-Admin-Key": "test-admin-key"})
    assert legacy.status_code == 401


def test_admin_overview_rejects_placeholder_key(client, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "admin_api_key", "change-me-in-production")
    response = client.get(
        "/v1/admin/overview",
        headers={"X-Admin-API-Key": "change-me-in-production"},
    )
    assert response.status_code == 403

    monkeypatch.setattr(settings, "admin_api_key", "")
    empty = client.get("/v1/admin/overview", headers={"X-Admin-API-Key": "anything"})
    assert empty.status_code == 403


def test_admin_overview_returns_counts_and_recent_workspaces(client):
    slug = f"overview-{_uid()}"
    created = client.post(
        "/v1/workspaces",
        json={
            "slug": slug,
            "name": "Overview Salon",
            "owner_email": "overview@example.com",
            "business_category": "salon",
            "service_zip_codes": ["78704"],
            "directory_opt_in": True,
        },
        headers={"X-Admin-Key": "test-admin-key"},
    )
    assert created.status_code == 200, created.text
    workspace_id = created.json()["id"]

    async def _seed():
        async with SessionLocal() as db:
            db.add(StaffMember(workspace_id=workspace_id, name="Aisha", role="stylist"))
            db.add(
                Booking(
                    workspace_id=workspace_id,
                    customer_name="Pat",
                    customer_email="pat@example.com",
                    event_type_uri="internal://cut",
                    scheduled_for=datetime.now(timezone.utc) + timedelta(days=1),
                    duration_minutes=30,
                    service_name="Cut",
                )
            )
            db.add(
                ChatSession(
                    workspace_id=workspace_id,
                    messages=[
                        {"role": "user", "content": "Hi"},
                        {"role": "assistant", "content": "Hello"},
                    ],
                )
            )
            old = Workspace(
                slug=f"old-{_uid()}",
                name="Old Shop",
                owner_email="old@example.com",
                created_at=datetime.now(timezone.utc) - timedelta(days=10),
            )
            db.add(old)
            await db.commit()

    run(client, _seed)

    before = client.get("/v1/admin/overview", headers={"X-Admin-API-Key": "test-admin-key"})
    assert before.status_code == 200, before.text
    payload = before.json()
    totals = payload["totals"]
    for key in (
        "workspaces",
        "signups_last_24h",
        "signups_last_7d",
        "staff_members",
        "bookings",
        "chat_sessions",
        "chat_messages",
        "directory_opt_in_workspaces",
    ):
        assert key in totals
        assert isinstance(totals[key], int)

    assert totals["workspaces"] >= 2
    assert totals["signups_last_24h"] >= 1
    assert totals["signups_last_7d"] >= 1
    assert totals["staff_members"] >= 1
    assert totals["bookings"] >= 1
    assert totals["chat_sessions"] >= 1
    assert totals["chat_messages"] >= 2
    assert totals["directory_opt_in_workspaces"] >= 1
    assert totals["signups_last_7d"] <= totals["workspaces"]
    assert totals["signups_last_24h"] <= totals["signups_last_7d"]

    recent = payload["recent_workspaces"]
    assert len(recent) <= 25
    match = next(row for row in recent if row["slug"] == slug)
    assert match["business_name"] == "Overview Salon"
    assert match["owner_email"] == "overview@example.com"
    assert match["business_category"] == "salon"
    assert match["service_zip_codes"] == ["78704"]
    assert match["directory_opt_in"] is True
    assert match["staff_count"] == 1
    assert match["bookings_count"] == 1
    assert match["created_at"]
    created_times = [row["created_at"] for row in recent]
    assert created_times == sorted(created_times, reverse=True)
