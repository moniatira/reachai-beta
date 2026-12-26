"""demo-salon simulated calendar, contact details, and chat access."""
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest

from app.core.branding import DEFAULT_BRAND_PRIMARY, DEMO_CONTACT_EMAIL
from app.services.calendar.demo_provider import DemoCalendarProvider
from app.services.demo_workspace import DEMO_SERVICES


@pytest.mark.asyncio
async def test_demo_provider_lists_sample_services():
    provider = DemoCalendarProvider()
    services = await provider.list_services()
    names = {s.name for s in services}
    assert names == {s["name"] for s in DEMO_SERVICES}
    assert all(s.id.startswith("demo-") for s in services)


@pytest.mark.asyncio
async def test_demo_provider_returns_sample_slots():
    provider = DemoCalendarProvider()
    start = datetime.now(timezone.utc) + timedelta(days=1)
    end = start + timedelta(days=7)
    slots = await provider.find_available_slots("demo-haircut", start, end, max_slots=5)
    assert len(slots) >= 1
    assert all(slot.service_id == "demo-haircut" for slot in slots)
    assert all(slot.start >= start for slot in slots)
    from zoneinfo import ZoneInfo
    local_hours = [slot.start.astimezone(ZoneInfo("America/New_York")).hour for slot in slots]
    assert all(9 <= hour < 18 for hour in local_hours)


@pytest.mark.asyncio
async def test_demo_provider_confirms_without_external_calendar():
    from app.services.calendar.base import BookingRequest, CalendarSlot

    provider = DemoCalendarProvider()
    start = datetime.now(timezone.utc) + timedelta(days=3)
    slot = CalendarSlot(
        start=start,
        end=start + timedelta(minutes=45),
        service_id="demo-haircut",
    )
    confirmation = await provider.create_booking(
        BookingRequest(
            service_id="demo-haircut",
            slot=slot,
            customer_name="Test Visitor",
            customer_email="visitor@example.com",
        )
    )
    assert confirmation.booking_id.startswith("demo-")
    assert confirmation.requires_customer_confirmation is False


def test_demo_workspace_seed_uses_clean_contact_and_teal(client):
    widget = client.get("/v1/widget/demo-salon.js")
    assert widget.status_code == 200
    assert "Demo Salon" in widget.text
    assert DEFAULT_BRAND_PRIMARY in widget.text

    # Admin fetch confirms seeded contact + branding.
    # Workspace GET requires admin or owner.
    response = client.get(
        "/v1/workspaces/demo-salon",
        headers={"X-Admin-Key": "test-admin-key"},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["owner_email"] == DEMO_CONTACT_EMAIL
    assert data["brand_primary"] == DEFAULT_BRAND_PRIMARY
    assert "atmon@example.com" not in str(data)
    assert "example.com" not in data["owner_email"]


def test_demo_salon_chat_does_not_require_live_calendar(client):
    async def fake_chat_turn(db, workspace, session_id, messages, user_message, user_timezone=None):
        return (
            "We offer Haircut, Color & highlights, Beard trim, and Blowout.",
            messages + [{"role": "user", "content": user_message}],
            {},
        )

    with patch("app.api.chat.chat_turn", new=AsyncMock(side_effect=fake_chat_turn)):
        response = client.post(
            "/v1/chat",
            json={
                "workspace_slug": "demo-salon",
                "message": "What services do you offer?",
                "timezone": "America/New_York",
            },
        )
    assert response.status_code == 200
    data = response.json()
    assert "Haircut" in data["reply"]
    assert "atmon@example.com" not in data["reply"]
    assert data["workspace_name"] == "Demo Salon"
