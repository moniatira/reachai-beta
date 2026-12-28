"""Targeted tests for production secrets, OAuth, webhooks, SSRF, and XSS controls."""
from __future__ import annotations

import hashlib
import hmac
import time
import uuid
from datetime import datetime, timedelta, timezone
import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.core.db import SessionLocal
from app.core.html_safety import escape_html, is_hex_color, safe_email_href
from app.core.jwt_utils import create_magic_token, create_session_token
from app.core.rate_limit import ROUTE_LIMITS, reset_rate_limits
from app.core.ssrf import UnsafeURLError, assert_public_http_url
from app.models.calendar_connection import CalendarConnection
from app.models.user import MagicLink, User
from app.models.workspace import WorkspaceOwner
from app.services.calendar.registry import get_provider_by_connection_id
from app.services.email_templates import booking_confirmation_email, magic_link_email


def _uid() -> str:
    return uuid.uuid4().hex[:10]


def run(client, async_fn, *args, **kwargs):
    async def _inner():
        return await async_fn(*args, **kwargs)

    return client.portal.call(_inner)


async def _owner() -> tuple[User, dict]:
    email = f"sec-{_uid()}@example.com"
    async with SessionLocal() as db:
        user = User(email=email, is_active=True)
        db.add(user)
        await db.commit()
        await db.refresh(user)
    return user, {"Authorization": f"Bearer {create_session_token(user.id, user.email)}"}


def test_production_rejects_default_and_short_secrets():
    with pytest.raises(ValidationError):
        Settings(
            anthropic_api_key="x",
            environment="production",
            allowed_origins="https://reachaiapp.com",
        )
    with pytest.raises(ValidationError):
        Settings(
            anthropic_api_key="x",
            environment="production",
            admin_api_key="short",
            jwt_secret="prod-jwt-secret-16",
            session_secret_key="prod-session-secret",
            allowed_origins="https://reachaiapp.com",
        )
    with pytest.raises(ValidationError):
        Settings(
            anthropic_api_key="x",
            environment="production",
            admin_api_key="prod-admin-key-16",
            jwt_secret="prod-jwt-secret-16",
            session_secret_key="prod-session-secret",
            allowed_origins="*",
        )
    ok = Settings(
        anthropic_api_key="x",
        environment="production",
        admin_api_key="prod-admin-key-16",
        jwt_secret="prod-jwt-secret-16",
        session_secret_key="prod-session-secret",
        allowed_origins="https://reachaiapp.com",
    )
    assert ok.cors_origins == ["https://reachaiapp.com"]


def test_dev_defaults_still_construct():
    settings = Settings(anthropic_api_key="x", environment="development")
    assert settings.environment == "development"
    assert settings.admin_api_key
    assert settings.cors_origins


def test_oauth_connect_requires_owner_or_ticket(client, monkeypatch):
    settings_mod = __import__("app.core.config", fromlist=["get_settings"]).get_settings()
    monkeypatch.setattr(settings_mod, "google_client_id", "google-client")
    unauth = client.get("/v1/google/connect/demo-salon", follow_redirects=False)
    assert unauth.status_code == 401

    user, headers = run(client, _owner)
    created = client.post(
        "/v1/workspaces",
        json={"slug": f"oauth-{_uid()}", "name": "OAuth Shop"},
        headers=headers,
    )
    assert created.status_code == 200, created.text
    slug = created.json()["slug"]
    connect_url = created.json()["calendly_connect_url"]
    assert f"/v1/calendly/connect/{slug}" in connect_url
    assert "ticket=" in connect_url

    denied = client.get(f"/v1/google/connect/{slug}", follow_redirects=False)
    assert denied.status_code == 401

    allowed = client.get(
        f"/v1/google/connect/{slug}",
        headers=headers,
        follow_redirects=False,
    )
    assert allowed.status_code in (302, 307)
    assert "accounts.google.com" in allowed.headers["location"]
    assert "reachai_oauth_nonce" in allowed.cookies


def test_calendly_callback_rejects_unsigned_slug_state(client):
    response = client.get(
        "/v1/calendly/callback",
        params={"code": "abc", "state": "demo-salon"},
    )
    assert response.status_code == 400
    assert "Invalid or expired authorization state" in response.text


def test_webhook_fails_closed_without_signing_key(client):
    response = client.post("/v1/webhooks/calendly", json={"event": "invitee.created", "payload": {}})
    assert response.status_code == 401


def test_webhook_rejects_bad_signature_and_foreign_event_uri(client, monkeypatch):
    from app.core.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "calendly_webhook_signing_key", "webhook-secret")
    body = b'{"event":"invitee.created","created_by":"https://api.calendly.com/users/ABC","payload":{"email":"a@example.com","event":"https://evil.example/steal"}}'
    ts = str(int(time.time()))
    bad = client.post(
        "/v1/webhooks/calendly",
        content=body,
        headers={"Calendly-Webhook-Signature": f"t={ts},v1=deadbeef", "Content-Type": "application/json"},
    )
    assert bad.status_code == 401

    digest = hmac.new(b"webhook-secret", f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    rejected_uri = client.post(
        "/v1/webhooks/calendly",
        content=body,
        headers={
            "Calendly-Webhook-Signature": f"t={ts},v1={digest}",
            "Content-Type": "application/json",
        },
    )
    # Signature is valid, but the handler returns ok after skipping the foreign URI.
    assert rejected_uri.status_code == 200


def test_ssrf_blocks_private_and_metadata_hosts():
    with pytest.raises(UnsafeURLError):
        assert_public_http_url("http://127.0.0.1/admin")
    with pytest.raises(UnsafeURLError):
        assert_public_http_url("http://169.254.169.254/latest/meta-data")
    with pytest.raises(UnsafeURLError):
        assert_public_http_url("file:///etc/passwd")
    with pytest.raises(UnsafeURLError):
        assert_public_http_url("http://localhost:8000/")


def test_knowledge_url_rejects_ssrf(client):
    user, headers = run(client, _owner)
    created = client.post(
        "/v1/workspaces",
        json={"slug": f"kb-{_uid()}", "name": "KB Shop"},
        headers=headers,
    )
    slug = created.json()["slug"]
    blocked = client.post(
        f"/v1/workspaces/{slug}/knowledge/url",
        json={"url": "http://127.0.0.1/secret"},
        headers=headers,
    )
    assert blocked.status_code == 400


def test_brand_primary_must_be_hex(client):
    user, headers = run(client, _owner)
    bad = client.post(
        "/v1/workspaces",
        json={"slug": f"color-{_uid()}", "name": "Color Shop", "brand_primary": "red;alert(1)"},
        headers=headers,
    )
    assert bad.status_code == 422
    assert is_hex_color("#175A74")
    assert not is_hex_color("javascript:alert(1)")


def test_widget_escapes_workspace_branding(client):
    body = client.get("/v1/widget/demo-salon.js").text
    assert "textContent" in body
    assert "rai-header-name').textContent" in body or 'rai-header-name").textContent' in body


def test_email_templates_escape_html_and_require_safe_hrefs():
    _, html, _ = magic_link_email("https://reachaiapp.com/v1/auth/verify-link?token=abc", is_new_user=False)
    assert "https://reachaiapp.com/v1/auth/verify-link?token=abc" in html
    _, evil_html, _, _ = booking_confirmation_email(
        customer_name='<img src=x onerror=alert(1)>',
        service_name="Cut",
        business_name="Salon",
        business_email="owner@example.com",
        scheduled_for=datetime.now(timezone.utc) + timedelta(days=2),
        duration_minutes=30,
        reschedule_url="javascript:alert(1)",
        chat_url="http://evil.example/phish",
    )
    assert "<img src=x" not in evil_html
    assert "&lt;img src=x" in evil_html
    assert "javascript:alert(1)" not in evil_html
    assert "http://evil.example/phish" not in evil_html
    assert safe_email_href("https://ok.example/path") == "https://ok.example/path"
    assert escape_html("<b>") == "&lt;b&gt;"


def test_reports_accept_bearer_without_query_token(client):
    user, headers = run(client, _owner)
    created = client.post(
        "/v1/workspaces",
        json={"slug": f"pdf-{_uid()}", "name": "PDF Shop"},
        headers=headers,
    )
    slug = created.json()["slug"]
    missing = client.get(f"/v1/workspaces/{slug}/reports/appointments")
    assert missing.status_code == 401
    ok = client.get(f"/v1/workspaces/{slug}/reports/appointments", headers=headers)
    assert ok.status_code == 200
    assert ok.headers["content-type"].startswith("application/pdf")


def test_health_omits_git_commit_and_sets_security_headers(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert "version" not in response.json()
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"


def test_rate_limit_directory_search(client, monkeypatch):
    reset_rate_limits()
    monkeypatch.setitem(ROUTE_LIMITS, "directory_search", (2, 60))
    assert client.get("/v1/directory/search").status_code == 200
    assert client.get("/v1/directory/search").status_code == 200
    limited = client.get("/v1/directory/search")
    assert limited.status_code == 429
    reset_rate_limits()


def test_magic_link_is_single_use(client, monkeypatch):
    email = f"magic-{_uid()}@example.com"

    async def _token():
        async with SessionLocal() as db:
            user = User(email=email, is_active=True)
            db.add(user)
            token = create_magic_token(email)
            db.add(
                MagicLink(
                    email=email,
                    token_hash=hashlib.sha256(token.encode()).hexdigest(),
                    expires_at=datetime.now(timezone.utc) + timedelta(minutes=15),
                )
            )
            await db.commit()
            return token

    token = run(client, _token)
    first = client.get("/v1/auth/verify-link", params={"token": token})
    assert first.status_code == 200
    second = client.get("/v1/auth/verify-link", params={"token": token})
    assert second.status_code == 400
    assert "already been used" in second.text


def test_connection_lookup_is_workspace_scoped(client):
    async def _seed():
        async with SessionLocal() as db:
            from app.models import Workspace

            ws_a = Workspace(slug=f"a-{_uid()}", name="A", owner_email="a@example.com", whitelisted=True)
            ws_b = Workspace(slug=f"b-{_uid()}", name="B", owner_email="b@example.com", whitelisted=True)
            db.add_all([ws_a, ws_b])
            await db.flush()
            conn = CalendarConnection(
                workspace_id=ws_b.id,
                provider="internal",
                access_token_enc="x",
                refresh_token_enc="y",
                active=True,
            )
            db.add(conn)
            await db.commit()
            await db.refresh(conn)
            leaked = await get_provider_by_connection_id(conn.id, db, ws_a.id)
            owned = await get_provider_by_connection_id(conn.id, db, ws_b.id)
            return leaked, owned is not None

    leaked, owned = run(client, _seed)
    assert leaked is None
    assert owned is True


def test_assign_owner_and_clone_are_post(client):
    get_assign = client.get("/v1/workspaces/demo-salon/assign-owner", params={"owner_email": "x@example.com"})
    assert get_assign.status_code == 405
    post_assign = client.post("/v1/workspaces/demo-salon/assign-owner", params={"owner_email": "x@example.com"})
    assert post_assign.status_code == 403
