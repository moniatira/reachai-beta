"""Multi-workspace, multi-staff calendar, routing, master calendar, and utilization."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import inspect, select

from app.core.db import SessionLocal, engine
from app.core.jwt_utils import create_session_token
from app.models import Booking, Workspace
from app.models.calendar_connection import CalendarConnection
from app.models.user import User
from app.services.claude import _execute_tool
from app.services.staff_scheduling import assign_staff_for_booking, pooled_slots


def _uid() -> str:
    return uuid.uuid4().hex[:10]


def run(client, async_fn, *args, **kwargs):
    async def _inner():
        return await async_fn(*args, **kwargs)

    return client.portal.call(_inner)


async def _create_owner(email: str | None = None) -> tuple[User, dict]:
    email = email or f"owner-{_uid()}@example.com"
    async with SessionLocal() as db:
        user = User(email=email, is_active=True)
        db.add(user)
        await db.commit()
        await db.refresh(user)
    token = create_session_token(user.id, user.email)
    return user, {"Authorization": f"Bearer {token}"}


def _create_workspace(client, headers, slug: str | None = None, **extra):
    slug = slug or f"shop-{_uid()}"
    payload = {"slug": slug, "name": extra.pop("name", "Test Shop"), **extra}
    response = client.post("/v1/workspaces", json=payload, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def _next_weekday(days_ahead: int = 3) -> datetime:
    dt = datetime.now(timezone.utc) + timedelta(days=days_ahead)
    while dt.weekday() >= 5:
        dt += timedelta(days=1)
    return dt.replace(hour=15, minute=0, second=0, microsecond=0)


def test_migration_created_staff_and_directory_columns(client):
    async def _inspect():
        async with engine.connect() as conn:
            tables = await conn.run_sync(lambda sync_conn: inspect(sync_conn).get_table_names())
            workspace_cols = await conn.run_sync(
                lambda sync_conn: {c["name"] for c in inspect(sync_conn).get_columns("workspaces")}
            )
            booking_cols = await conn.run_sync(
                lambda sync_conn: {c["name"] for c in inspect(sync_conn).get_columns("bookings")}
            )
        return tables, workspace_cols, booking_cols

    tables, workspace_cols, booking_cols = run(client, _inspect)
    assert "staff_members" in tables
    for col in (
        "booking_routing",
        "weekly_hours",
        "master_calendar_connection_id",
        "business_category",
        "service_zip_codes",
        "service_radius_miles",
        "directory_opt_in",
    ):
        assert col in workspace_cols
    for col in ("staff_member_id", "status", "master_event_uri"):
        assert col in booking_cols


def test_solo_workspace_stays_backward_compatible(client):
    demo = client.get("/v1/workspaces/demo-salon", headers={"X-Admin-Key": "test-admin-key"})
    assert demo.status_code == 200
    data = demo.json()
    assert data["slug"] == "demo-salon"
    assert data["directory_opt_in"] is False
    staff = client.get("/v1/workspaces/demo-salon/staff", headers={"X-Admin-Key": "test-admin-key"})
    assert staff.status_code == 200
    assert staff.json() == []


def test_owner_can_create_and_list_multiple_workspaces(client):
    _user, headers = run(client, _create_owner)
    first = _create_workspace(client, headers, name="Downtown Plumbing")
    second = _create_workspace(client, headers, name="Westside Plumbing")
    listed = client.get("/v1/workspaces/me", headers=headers)
    assert listed.status_code == 200
    slugs = {item["slug"] for item in listed.json()}
    assert first["slug"] in slugs
    assert second["slug"] in slugs
    assert len(listed.json()) >= 2


def test_staff_crud_and_calendar_linkage(client):
    _user, headers = run(client, _create_owner)
    workspace = _create_workspace(client, headers)
    slug = workspace["slug"]

    created = client.post(
        f"/v1/workspaces/{slug}/staff",
        json={
            "name": "Aisha",
            "role": "Stylist",
            "email": "aisha@example.com",
            "phone": "555-0100",
            "color": "#175A74",
            "weekly_hours": {"mon": [{"start": "09:00", "end": "17:00"}]},
            "service_ids": ["default-30min"],
        },
        headers=headers,
    )
    assert created.status_code == 200, created.text
    staff = created.json()
    assert staff["name"] == "Aisha"
    assert staff["role"] == "Stylist"
    assert staff["calendar_provider"] == "internal"
    assert staff["is_active"] is True
    staff_id = staff["id"]

    listed = client.get(f"/v1/workspaces/{slug}/staff", headers=headers)
    assert listed.status_code == 200
    assert len(listed.json()) == 1

    patched = client.patch(
        f"/v1/workspaces/{slug}/staff/{staff_id}",
        json={"role": "Lead Stylist", "color": "#0F6E56"},
        headers=headers,
    )
    assert patched.status_code == 200
    assert patched.json()["role"] == "Lead Stylist"

    linked = client.post(
        f"/v1/workspaces/{slug}/staff/{staff_id}/calendar",
        json={"provider": "internal", "external_calendar_id": "aisha-chair"},
        headers=headers,
    )
    assert linked.status_code == 200
    assert linked.json()["external_calendar_id"] == "aisha-chair"

    async def _insert_conn():
        async with SessionLocal() as db:
            conn = CalendarConnection(
                workspace_id=workspace["id"],
                provider="google",
                access_token_enc="enc-access",
                refresh_token_enc="enc-refresh",
                account_email="aisha@example.com",
                account_id=f"google-{_uid()}",
                active=True,
            )
            db.add(conn)
            await db.commit()
            await db.refresh(conn)
            return conn.id

    conn_id = run(client, _insert_conn)

    oauth_link = client.post(
        f"/v1/workspaces/{slug}/staff/{staff_id}/calendar",
        json={
            "provider": "google",
            "calendar_connection_id": conn_id,
            "external_calendar_id": "primary",
        },
        headers=headers,
    )
    assert oauth_link.status_code == 200, oauth_link.text
    assert oauth_link.json()["calendar_connection_id"] == conn_id
    assert oauth_link.json()["calendar_provider"] == "google"

    deleted = client.delete(f"/v1/workspaces/{slug}/staff/{staff_id}", headers=headers)
    assert deleted.status_code == 200
    remaining = client.get(f"/v1/workspaces/{slug}/staff", headers=headers)
    assert remaining.json() == []


def test_availability_pooling_and_routing_without_double_booking(client):
    _user, headers = run(client, _create_owner)
    workspace = _create_workspace(client, headers, booking_routing="least_booked")
    slug = workspace["slug"]
    aisha = client.post(
        f"/v1/workspaces/{slug}/staff",
        json={"name": "Aisha", "role": "Stylist"},
        headers=headers,
    ).json()
    ben = client.post(
        f"/v1/workspaces/{slug}/staff",
        json={"name": "Ben", "role": "Stylist"},
        headers=headers,
    ).json()

    start = _next_weekday(4)
    end = start + timedelta(days=2)

    async def _exercise():
        async with SessionLocal() as db:
            ws = (await db.execute(select(Workspace).where(Workspace.slug == slug))).scalar_one()
            pooled = await pooled_slots(db, ws, "default-30min", start, end, max_slots=20)
            staff_ids = {slot["staff_member_id"] for slot in pooled}
            assert aisha["id"] in staff_ids
            assert ben["id"] in staff_ids

            db.add(
                Booking(
                    workspace_id=ws.id,
                    session_id="seed",
                    customer_name="Pat",
                    customer_email="pat@example.com",
                    event_type_uri="default-30min",
                    event_uri="internal-seed",
                    scheduled_for=start - timedelta(days=1),
                    duration_minutes=30,
                    service_name="Consultation",
                    staff_member_id=aisha["id"],
                    staff_name="Aisha",
                    status="confirmed",
                )
            )
            await db.commit()

            chosen = await assign_staff_for_booking(db, ws, start, 30, service_id="default-30min")
            assert chosen is not None
            assert chosen.id == ben["id"]

            jordan_email = f"jordan-{_uid()}@example.com"
            riley_email = f"riley-{_uid()}@example.com"
            sam_email = f"sam-{_uid()}@example.com"
            casey_email = f"casey-{_uid()}@example.com"
            booked = await _execute_tool(
                db,
                ws,
                "session-1",
                "confirm_booking",
                {
                    "customer_name": "Jordan",
                    "customer_email": jordan_email,
                    "service_id": "default-30min",
                    "service_name": "Consultation",
                    "scheduled_for": start.isoformat(),
                    "duration_minutes": 30,
                },
                {},
            )
            assert booked.get("booking_confirmed") is True
            await db.commit()

            booking = (
                await db.execute(select(Booking).where(Booking.customer_email == jordan_email))
            ).scalar_one()
            assert booking.staff_member_id == ben["id"]

            second = await _execute_tool(
                db,
                ws,
                "session-2",
                "confirm_booking",
                {
                    "customer_name": "Riley",
                    "customer_email": riley_email,
                    "service_id": "default-30min",
                    "service_name": "Consultation",
                    "scheduled_for": start.isoformat(),
                    "duration_minutes": 30,
                },
                {},
            )
            assert second.get("booking_confirmed") is True
            await db.commit()
            riley = (
                await db.execute(select(Booking).where(Booking.customer_email == riley_email))
            ).scalar_one()
            assert riley.staff_member_id == aisha["id"]

            third = await _execute_tool(
                db,
                ws,
                "session-3",
                "confirm_booking",
                {
                    "customer_name": "Sam",
                    "customer_email": sam_email,
                    "service_id": "default-30min",
                    "service_name": "Consultation",
                    "scheduled_for": start.isoformat(),
                    "duration_minutes": 30,
                },
                {},
            )
            assert "error" in third

            preferred = await _execute_tool(
                db,
                ws,
                "session-4",
                "confirm_booking",
                {
                    "customer_name": "Casey",
                    "customer_email": casey_email,
                    "service_id": "default-30min",
                    "service_name": "Consultation",
                    "scheduled_for": (start + timedelta(hours=2)).isoformat(),
                    "duration_minutes": 30,
                    "staff_name": "Aisha",
                },
                {},
            )
            assert preferred.get("booking_confirmed") is True
            await db.commit()
            casey = (
                await db.execute(select(Booking).where(Booking.customer_email == casey_email))
            ).scalar_one()
            assert casey.staff_member_id == aisha["id"]

    run(client, _exercise)


def test_round_robin_assignment(client):
    _user, headers = run(client, _create_owner)
    workspace = _create_workspace(client, headers, booking_routing="round_robin")
    slug = workspace["slug"]
    first = client.post(
        f"/v1/workspaces/{slug}/staff", json={"name": "One"}, headers=headers
    ).json()
    second = client.post(
        f"/v1/workspaces/{slug}/staff", json={"name": "Two"}, headers=headers
    ).json()
    slot_a = _next_weekday(5)
    slot_b = slot_a + timedelta(hours=2)

    async def _assign():
        async with SessionLocal() as db:
            ws = (await db.execute(select(Workspace).where(Workspace.slug == slug))).scalar_one()
            one = await assign_staff_for_booking(db, ws, slot_a, 30)
            two = await assign_staff_for_booking(db, ws, slot_b, 30)
            await db.commit()
            return one.id, two.id

    one_id, two_id = run(client, _assign)
    assert {one_id, two_id} == {first["id"], second["id"]}
    assert one_id != two_id


def test_master_calendar_aggregation_and_sync_metadata(client):
    _user, headers = run(client, _create_owner)
    workspace = _create_workspace(client, headers)
    slug = workspace["slug"]
    staff = client.post(
        f"/v1/workspaces/{slug}/staff", json={"name": "Morgan", "color": "#175A74"}, headers=headers
    ).json()

    async def _master_conn():
        async with SessionLocal() as db:
            master = CalendarConnection(
                workspace_id=workspace["id"],
                provider="internal",
                access_token_enc="internal",
                refresh_token_enc="internal",
                account_id=f"master-{_uid()}",
                is_master=True,
                active=True,
            )
            db.add(master)
            await db.commit()
            await db.refresh(master)
            return master.id

    master_id = run(client, _master_conn)

    patched = client.patch(
        f"/v1/workspaces/{slug}/settings",
        json={"master_calendar_connection_id": master_id, "master_external_calendar_id": "master"},
        headers=headers,
    )
    assert patched.status_code == 200, patched.text

    start = _next_weekday(6)

    async def _book():
        async with SessionLocal() as db:
            ws = (await db.execute(select(Workspace).where(Workspace.slug == slug))).scalar_one()
            taylor_email = f"taylor-{_uid()}@example.com"
            result = await _execute_tool(
                db,
                ws,
                "session-master",
                "confirm_booking",
                {
                    "customer_name": "Taylor",
                    "customer_email": taylor_email,
                    "service_id": "default-30min",
                    "service_name": "Consultation",
                    "scheduled_for": start.isoformat(),
                    "duration_minutes": 45,
                    "staff_member_id": staff["id"],
                },
                {},
            )
            assert result.get("booking_confirmed") is True
            await db.commit()
            booking = (
                await db.execute(select(Booking).where(Booking.customer_email == taylor_email))
            ).scalar_one()
            return booking.staff_member_id, booking.event_uri, booking.master_event_uri

    staff_member_id, event_uri, master_event_uri = run(client, _book)
    assert staff_member_id == staff["id"]
    assert event_uri
    assert master_event_uri
    assert master_event_uri != event_uri

    day = start.date().isoformat()
    calendar = client.get(
        f"/v1/workspaces/{slug}/master-calendar",
        params={"start_date": day, "end_date": day},
        headers=headers,
    )
    assert calendar.status_code == 200, calendar.text
    body = calendar.json()
    assert body["booking_count"] >= 1
    match = next(e for e in body["events"] if e["kind"] == "booking")
    assert match["staff_id"] == staff["id"]
    assert match["staff_name"] == "Morgan"
    assert match["master_event_uri"]


def test_utilization_math_and_cancelled_exclusion(client):
    _user, headers = run(client, _create_owner)
    workspace = _create_workspace(
        client,
        headers,
        weekly_hours={
            "mon": [{"start": "09:00", "end": "17:00"}],
            "tue": [{"start": "09:00", "end": "17:00"}],
            "wed": [{"start": "09:00", "end": "17:00"}],
            "thu": [{"start": "09:00", "end": "17:00"}],
            "fri": [{"start": "09:00", "end": "17:00"}],
            "sat": [],
            "sun": [],
        },
        timezone="UTC",
    )
    slug = workspace["slug"]
    staff = client.post(
        f"/v1/workspaces/{slug}/staff",
        json={"name": "Priya", "role": "Technician"},
        headers=headers,
    ).json()

    monday = datetime(2026, 6, 8, 10, 0, tzinfo=timezone.utc)  # Monday

    async def _seed():
        async with SessionLocal() as db:
            db.add(
                Booking(
                    workspace_id=workspace["id"],
                    customer_name="Kept",
                    customer_email="kept@example.com",
                    event_type_uri="default-30min",
                    scheduled_for=monday,
                    duration_minutes=60,
                    service_name="Repair",
                    staff_member_id=staff["id"],
                    staff_name="Priya",
                    status="confirmed",
                )
            )
            db.add(
                Booking(
                    workspace_id=workspace["id"],
                    customer_name="Gone",
                    customer_email="gone@example.com",
                    event_type_uri="default-30min",
                    scheduled_for=monday + timedelta(hours=2),
                    duration_minutes=90,
                    service_name="Repair",
                    staff_member_id=staff["id"],
                    staff_name="Priya",
                    status="cancelled",
                )
            )
            await db.commit()

    run(client, _seed)

    report = client.get(
        f"/v1/workspaces/{slug}/utilization",
        params={"start_date": "2026-06-08", "end_date": "2026-06-08"},
        headers=headers,
    )
    assert report.status_code == 200, report.text
    data = report.json()
    row = data["staff"][0]
    assert row["staff_id"] == staff["id"]
    assert row["bookings_count"] == 2
    assert row["cancelled_count"] == 1
    assert row["booked_minutes"] == 60
    assert row["available_minutes"] == 8 * 60
    assert row["utilization_pct"] == 12.5
    assert data["rollup"]["total_booked_minutes"] == 60
    assert data["rollup"]["daily_breakdown"][0]["date"] == "2026-06-08"

    owner_report = client.get(
        "/v1/utilization",
        params={"start_date": "2026-06-08", "end_date": "2026-06-08"},
        headers=headers,
    )
    assert owner_report.status_code == 200
    assert owner_report.json()["workspace_count"] >= 1


def test_tenant_isolation_for_staff_calendar_and_utilization(client):
    _owner, owner_headers = run(client, _create_owner)
    _other, other_headers = run(client, _create_owner)
    workspace = _create_workspace(client, owner_headers)
    slug = workspace["slug"]
    client.post(f"/v1/workspaces/{slug}/staff", json={"name": "Owner Staff"}, headers=owner_headers)

    for path in (
        f"/v1/workspaces/{slug}/staff",
        f"/v1/workspaces/{slug}/master-calendar?start_date=2026-06-01&end_date=2026-06-02",
        f"/v1/workspaces/{slug}/utilization?start_date=2026-06-01&end_date=2026-06-02",
    ):
        denied = client.get(path, headers=other_headers)
        assert denied.status_code in (403, 404), path

    missing = client.get(
        "/v1/utilization",
        params={
            "start_date": "2026-06-01",
            "end_date": "2026-06-02",
            "workspace_id": workspace["id"],
        },
        headers=other_headers,
    )
    assert missing.status_code in (403, 404)


def test_solo_workspace_booking_path_without_staff(client):
    """Workspaces with no staff keep the original single-calendar booking path."""

    async def _demo_tools():
        async with SessionLocal() as db:
            demo = (
                await db.execute(select(Workspace).where(Workspace.slug == "demo-salon"))
            ).scalar_one()
            slots = await _execute_tool(
                db,
                demo,
                "demo-session",
                "find_available_slots",
                {"service_id": "demo-haircut", "days_ahead": 7},
                {},
            )
            staff = await _execute_tool(db, demo, "demo-session", "list_staff", {}, {})
            return slots, staff

    slots, staff = run(client, _demo_tools)
    assert "slots" in slots
    assert staff["staff"] == []
