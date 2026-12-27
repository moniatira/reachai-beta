"""Directory opt-in fields and public zip/category search."""
from __future__ import annotations

import uuid

from app.core.db import SessionLocal
from app.core.jwt_utils import create_session_token
from app.models.user import User


def _uid() -> str:
    return uuid.uuid4().hex[:10]


def run(client, async_fn, *args, **kwargs):
    async def _inner():
        return await async_fn(*args, **kwargs)

    return client.portal.call(_inner)


async def _owner_headers() -> dict:
    email = f"dir-{_uid()}@example.com"
    async with SessionLocal() as db:
        user = User(email=email, is_active=True)
        db.add(user)
        await db.commit()
        await db.refresh(user)
        token = create_session_token(user.id, user.email)
    return {"Authorization": f"Bearer {token}"}


def test_workspace_create_omitting_directory_fields_stays_private(client):
    slug = f"plain-{_uid()}"
    created = client.post(
        "/v1/workspaces",
        json={"slug": slug, "name": "Plain Shop", "owner_email": "plain@example.com"},
        headers={"X-Admin-Key": "test-admin-key"},
    )
    assert created.status_code == 200, created.text
    data = created.json()
    assert data["directory_opt_in"] is False
    assert data["business_category"] is None
    assert data["service_zip_codes"] is None

    fetched = client.get(f"/v1/workspaces/{slug}", headers={"X-Admin-Key": "test-admin-key"})
    assert fetched.status_code == 200
    assert fetched.json()["directory_opt_in"] is False


def test_directory_fields_round_trip_and_search(client):
    headers = run(client, _owner_headers)
    slug = f"plumb-{_uid()}"
    created = client.post(
        "/v1/workspaces",
        json={
            "slug": slug,
            "name": "Austin Pipes",
            "business_category": "Plumbing",
            "service_zip_codes": "78701, 78702",
            "service_radius_miles": 15,
            "directory_opt_in": True,
        },
        headers=headers,
    )
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["business_category"] == "plumbing"
    assert body["service_zip_codes"] == ["78701", "78702"]
    assert body["service_radius_miles"] == 15
    assert body["directory_opt_in"] is True

    hidden_slug = f"hidden-{_uid()}"
    hidden = client.post(
        "/v1/workspaces",
        json={
            "slug": hidden_slug,
            "name": "Hidden Pipes",
            "business_category": "plumbing",
            "service_zip_codes": ["78701"],
            "directory_opt_in": False,
        },
        headers=headers,
    )
    assert hidden.status_code == 200

    search = client.get("/v1/directory/search", params={"zip": "78701", "category": "plumbing"})
    assert search.status_code == 200, search.text
    results = search.json()["results"]
    slugs = {row["workspace_slug"] for row in results}
    assert slug in slugs
    assert hidden_slug not in slugs
    match = next(row for row in results if row["workspace_slug"] == slug)
    assert set(match.keys()) == {
        "workspace_slug",
        "business_name",
        "business_category",
        "service_zip_codes",
        "next_open_slot",
    }
    blob = str(match).lower()
    assert "example.com" not in blob
    assert "token" not in blob
    assert match["business_name"] == "Austin Pipes"

    patched = client.patch(
        f"/v1/workspaces/{slug}/settings",
        json={"directory_opt_in": False, "service_zip_codes": ["78703"]},
        headers=headers,
    )
    assert patched.status_code == 200
    assert patched.json()["directory_opt_in"] is False
    assert patched.json()["service_zip_codes"] == ["78703"]

    after = client.get("/v1/directory/search", params={"zip": "78701", "category": "plumbing"})
    assert slug not in {row["workspace_slug"] for row in after.json()["results"]}


def test_onboarding_start_accepts_optional_directory_fields(client):
    headers = run(client, _owner_headers)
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
    workspace_id = started.json()["id"]
    slug = started.json()["slug"]

    fetched = client.get(f"/v1/workspaces/{slug}", headers=headers)
    assert fetched.status_code == 200
    assert fetched.json()["business_category"] == "hvac"
    assert fetched.json()["service_zip_codes"] == ["78705"]
    assert fetched.json()["directory_opt_in"] is True

    updated = client.patch(
        "/v1/onboarding/business",
        json={
            "workspace_id": workspace_id,
            "service_radius_miles": 20,
            "directory_opt_in": True,
        },
        headers=headers,
    )
    assert updated.status_code == 200

    omitted = client.post(
        "/v1/onboarding/start",
        json={"business_name": "No Directory Co"},
        headers=headers,
    )
    assert omitted.status_code == 200
    omitted_get = client.get(
        f"/v1/workspaces/{omitted.json()['slug']}",
        headers=headers,
    )
    assert omitted_get.json()["directory_opt_in"] is False


def test_directory_search_rejects_invalid_zip(client):
    response = client.get("/v1/directory/search", params={"zip": "abc"})
    assert response.status_code == 400
