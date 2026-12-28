"""Availability pooling, staff routing, and double-booking protection."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.access import is_demo_workspace
from app.models import Booking, Workspace
from app.models.calendar_connection import CalendarConnection
from app.models.staff import StaffMember
from app.services.calendar.base import CalendarProvider, CalendarSlot, slots_overlap
from app.services.calendar.demo_provider import DemoCalendarProvider
from app.services.calendar.internal_provider import InternalCalendarProvider
from app.services.calendar.registry import (
    get_all_providers_for_workspace,
    get_provider_by_connection_id,
    get_provider_for_workspace,
)
from app.services.staff_hours import derived_daily_capacity_minutes

logger = logging.getLogger(__name__)

ROUTING_STRATEGIES = {"least_booked", "round_robin", "preferred"}
ACTIVE_BOOKING_STATUSES = {None, "confirmed", "completed"}


def _aware(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


async def list_active_staff(db: AsyncSession, workspace_id: str) -> list[StaffMember]:
    result = await db.execute(
        select(StaffMember)
        .where(
            StaffMember.workspace_id == workspace_id,
            StaffMember.is_active.is_(True),
        )
        .order_by(StaffMember.created_at.asc())
    )
    return list(result.scalars().all())


async def workspace_has_active_staff(db: AsyncSession, workspace_id: str) -> bool:
    staff = await list_active_staff(db, workspace_id)
    return len(staff) > 0


def staff_handles_service(staff: StaffMember, service_id: str | None) -> bool:
    if not service_id:
        return True
    assigned = staff.service_ids or []
    if not assigned:
        return True
    return service_id in assigned


async def resolve_staff_member(
    db: AsyncSession,
    workspace: Workspace,
    staff_member_id: str | None = None,
    staff_name: str | None = None,
) -> StaffMember | None:
    """Resolve a staff row by id, calendar connection id, or display name."""
    if staff_member_id:
        staff = await db.get(StaffMember, staff_member_id)
        if staff and staff.workspace_id == workspace.id:
            return staff
        conn = await db.get(CalendarConnection, staff_member_id)
        if conn and conn.workspace_id == workspace.id and conn.staff_member_id:
            linked = await db.get(StaffMember, conn.staff_member_id)
            if linked:
                return linked
        if conn and conn.workspace_id == workspace.id:
            # Legacy connection-as-staff: synthesize a detached view via lookup by name.
            result = await db.execute(
                select(StaffMember).where(
                    StaffMember.workspace_id == workspace.id,
                    StaffMember.calendar_connection_id == conn.id,
                )
            )
            found = result.scalar_one_or_none()
            if found:
                return found
    if staff_name:
        needle = staff_name.strip().lower()
        result = await db.execute(
            select(StaffMember).where(StaffMember.workspace_id == workspace.id)
        )
        for staff in result.scalars().all():
            if staff.name.strip().lower() == needle:
                return staff
            if staff.email and staff.email.strip().lower() == needle:
                return staff
    return None


async def provider_for_staff(
    db: AsyncSession, workspace: Workspace, staff: StaffMember
) -> CalendarProvider:
    if is_demo_workspace(workspace):
        return DemoCalendarProvider(db=db, workspace_id=workspace.id)
    if staff.calendar_connection_id:
        provider = await get_provider_by_connection_id(
            staff.calendar_connection_id, db, workspace.id
        )
        if provider:
            return provider
    return InternalCalendarProvider(db=db, workspace=workspace, staff=staff)


async def staff_booking_count(
    db: AsyncSession,
    staff_id: str,
    start: datetime | None = None,
    end: datetime | None = None,
) -> int:
    filters = [
        Booking.staff_member_id == staff_id,
        or_(Booking.status.is_(None), Booking.status != "cancelled"),
    ]
    if start is not None:
        filters.append(Booking.scheduled_for >= start)
    if end is not None:
        filters.append(Booking.scheduled_for < end)
    result = await db.execute(select(func.count()).select_from(Booking).where(*filters))
    return int(result.scalar() or 0)


async def staff_is_free(
    db: AsyncSession,
    staff_id: str,
    start: datetime,
    duration_minutes: int,
    ignore_booking_id: str | None = None,
) -> bool:
    start = _aware(start)
    end = start + timedelta(minutes=duration_minutes)
    result = await db.execute(
        select(Booking).where(
            Booking.staff_member_id == staff_id,
            or_(Booking.status.is_(None), Booking.status != "cancelled"),
        )
    )
    for booking in result.scalars().all():
        if ignore_booking_id and booking.id == ignore_booking_id:
            continue
        bstart = _aware(booking.scheduled_for)
        bend = bstart + timedelta(minutes=booking.duration_minutes or 30)
        if slots_overlap(start, end, bstart, bend):
            return False
    return True


async def pooled_slots(
    db: AsyncSession,
    workspace: Workspace,
    service_id: str,
    start: datetime,
    end: datetime,
    staff_member_id: str | None = None,
    staff_name: str | None = None,
    max_slots: int = 10,
) -> list[dict[str, Any]]:
    """Return pooled open slots. Falls back to legacy calendar aggregation."""
    start = _aware(start)
    end = _aware(end)
    active_staff = await list_active_staff(db, workspace.id)

    if not active_staff:
        return await _legacy_slots(
            db, workspace, service_id, start, end, staff_member_id, max_slots
        )

    requested = await resolve_staff_member(db, workspace, staff_member_id, staff_name)
    eligible = [
        s
        for s in active_staff
        if staff_handles_service(s, service_id) and (requested is None or s.id == requested.id)
    ]
    if requested and requested not in eligible and requested.is_active:
        eligible = [requested] if staff_handles_service(requested, service_id) else []

    combined: list[dict[str, Any]] = []
    per_staff_cap = max(3, max_slots)
    for staff in eligible:
        try:
            provider = await provider_for_staff(db, workspace, staff)
            slots = await provider.find_available_slots(
                service_id, start, end, max_slots=per_staff_cap
            )
        except Exception as exc:
            logger.warning("Slot fetch failed for staff %s: %s", staff.id, exc)
            continue
        for slot in slots:
            if not await staff_is_free(db, staff.id, slot.start, int((slot.end - slot.start).total_seconds() // 60) or 30):
                continue
            combined.append(
                {
                    "start": slot.start,
                    "end": slot.end,
                    "start_time": slot.start.isoformat(),
                    "end_time": slot.end.isoformat(),
                    "staff_member_id": staff.id,
                    "staff_name": staff.name,
                    "staff_color": staff.color,
                    "service_id": slot.service_id,
                }
            )

    combined.sort(key=lambda item: (item["start_time"], item["staff_name"] or ""))
    return combined[:max_slots]


async def _legacy_slots(
    db: AsyncSession,
    workspace: Workspace,
    service_id: str,
    start: datetime,
    end: datetime,
    staff_member_id: str | None,
    max_slots: int,
) -> list[dict[str, Any]]:
    if staff_member_id:
        provider = await get_provider_by_connection_id(staff_member_id, db, workspace.id)
        if not provider:
            return []
        slots = await provider.find_available_slots(service_id, start, end, max_slots=max_slots)
        conn = await db.get(CalendarConnection, staff_member_id)
        if conn and conn.workspace_id != workspace.id:
            return []
        staff_label = (conn.staff_name or conn.account_email) if conn else None
        return [
            {
                "start": s.start,
                "end": s.end,
                "start_time": s.start.isoformat(),
                "end_time": s.end.isoformat(),
                "staff_member_id": staff_member_id,
                "staff_name": staff_label,
                "service_id": s.service_id,
            }
            for s in slots
        ]

    all_providers = await get_all_providers_for_workspace(workspace, db)
    combined: list[dict[str, Any]] = []
    for conn, provider in all_providers:
        try:
            slots = await provider.find_available_slots(service_id, start, end, max_slots=5)
        except Exception as exc:
            logger.warning("Slot fetch failed for connection %s: %s", conn.id, exc)
            continue
        staff_label = conn.staff_name or conn.account_email or f"{conn.provider} calendar"
        for slot in slots:
            combined.append(
                {
                    "start": slot.start,
                    "end": slot.end,
                    "start_time": slot.start.isoformat(),
                    "end_time": slot.end.isoformat(),
                    "staff_member_id": conn.id if len(all_providers) > 1 else None,
                    "staff_name": staff_label if len(all_providers) > 1 else None,
                    "service_id": slot.service_id,
                }
            )
    combined.sort(key=lambda item: item["start_time"])
    return combined[:max_slots]


async def assign_staff_for_booking(
    db: AsyncSession,
    workspace: Workspace,
    scheduled_for: datetime,
    duration_minutes: int,
    service_id: str | None = None,
    staff_member_id: str | None = None,
    staff_name: str | None = None,
) -> StaffMember | None:
    """Pick a staff member using preferred / round_robin / least_booked routing."""
    active_staff = await list_active_staff(db, workspace.id)
    if not active_staff:
        return None

    preferred = await resolve_staff_member(db, workspace, staff_member_id, staff_name)
    routing = (workspace.booking_routing or "least_booked").lower()
    if routing not in ROUTING_STRATEGIES:
        routing = "least_booked"

    eligible = [s for s in active_staff if staff_handles_service(s, service_id)]
    free: list[StaffMember] = []
    for staff in eligible:
        if await staff_is_free(db, staff.id, scheduled_for, duration_minutes):
            free.append(staff)

    if preferred:
        if preferred not in eligible:
            raise ValueError(f"{preferred.name} does not offer this service")
        if preferred not in free:
            raise ValueError(f"{preferred.name} is already booked at that time")
        workspace.last_assigned_staff_id = preferred.id
        return preferred

    if not free:
        raise ValueError("No staff members are available at that time")

    chosen: StaffMember
    if routing == "round_robin":
        ids = [s.id for s in free]
        last = workspace.last_assigned_staff_id
        if last in ids:
            idx = (ids.index(last) + 1) % len(ids)
            chosen = free[idx]
        else:
            # Continue rotation from the full active roster when possible.
            roster = [s.id for s in eligible]
            if last in roster:
                start_idx = roster.index(last)
                chosen = free[0]
                for offset in range(1, len(roster) + 1):
                    candidate_id = roster[(start_idx + offset) % len(roster)]
                    match = next((s for s in free if s.id == candidate_id), None)
                    if match:
                        chosen = match
                        break
            else:
                chosen = free[0]
    else:
        # least_booked (also the fallback for preferred when no name was given)
        counted: list[tuple[int, datetime, StaffMember]] = []
        for staff in free:
            count = await staff_booking_count(db, staff.id)
            counted.append((count, staff.created_at, staff))
        counted.sort(key=lambda item: (item[0], item[1]))
        chosen = counted[0][2]

    workspace.last_assigned_staff_id = chosen.id
    return chosen


async def next_open_slot_for_staff(
    db: AsyncSession,
    workspace: Workspace,
    staff: StaffMember,
    service_id: str = "default-30min",
    days_ahead: int = 14,
) -> str | None:
    now = datetime.now(timezone.utc)
    end = now + timedelta(days=days_ahead)
    slots = await pooled_slots(
        db,
        workspace,
        service_id,
        now,
        end,
        staff_member_id=staff.id,
        max_slots=1,
    )
    if not slots:
        return None
    return slots[0]["start_time"]


async def next_open_slot_for_workspace(
    db: AsyncSession,
    workspace: Workspace,
    days_ahead: int = 14,
) -> str | None:
    now = datetime.now(timezone.utc)
    end = now + timedelta(days=days_ahead)
    service_id = "default-30min"
    if workspace.services_config:
        service_id = next(iter(workspace.services_config.keys()), service_id)
    try:
        if await workspace_has_active_staff(db, workspace.id):
            slots = await pooled_slots(
                db, workspace, service_id, now, end, max_slots=1
            )
            return slots[0]["start_time"] if slots else None
        provider = await get_provider_for_workspace(workspace, db)
        if not provider:
            provider = InternalCalendarProvider(db=db, workspace=workspace)
        slots = await provider.find_available_slots(service_id, now, end, max_slots=1)
        return slots[0].start.isoformat() if slots else None
    except Exception as exc:
        logger.info("next_open_slot lookup failed for %s: %s", workspace.slug, exc)
        return None


async def attach_connection_to_staff(
    db: AsyncSession,
    workspace_id: str,
    connection: CalendarConnection,
    staff_id: str | None,
    staff_name: str | None = None,
) -> None:
    """Link a newly saved OAuth calendar connection to a staff member when requested."""
    staff = None
    if staff_id:
        staff = await db.get(StaffMember, staff_id)
        if staff and staff.workspace_id != workspace_id:
            staff = None
    if staff is None and staff_name:
        result = await db.execute(
            select(StaffMember).where(
                StaffMember.workspace_id == workspace_id,
                StaffMember.name == staff_name,
            )
        )
        staff = result.scalar_one_or_none()
    if staff is None:
        return
    staff.calendar_connection_id = connection.id
    staff.calendar_provider = connection.provider
    if connection.external_calendar_id:
        staff.external_calendar_id = connection.external_calendar_id
    connection.staff_member_id = staff.id
    connection.staff_name = staff.name


def staff_public_dict(staff: StaffMember, workspace: Workspace | None = None) -> dict[str, Any]:
    return {
        "id": staff.id,
        "workspace_id": staff.workspace_id,
        "name": staff.name,
        "role": staff.role,
        "email": staff.email,
        "phone": staff.phone,
        "color": staff.color,
        "is_active": staff.is_active,
        "weekly_hours": staff.weekly_hours,
        "daily_capacity_minutes": staff.daily_capacity_minutes
        if staff.daily_capacity_minutes is not None
        else derived_daily_capacity_minutes(staff, workspace),
        "service_ids": staff.service_ids or [],
        "calendar_provider": staff.calendar_provider or "internal",
        "calendar_connection_id": staff.calendar_connection_id,
        "external_calendar_id": staff.external_calendar_id,
        "created_at": staff.created_at.isoformat() if staff.created_at else None,
        "updated_at": staff.updated_at.isoformat() if staff.updated_at else None,
    }
