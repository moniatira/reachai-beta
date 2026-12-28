"""Master calendar aggregation and best-effort external mirroring."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Booking, Workspace
from app.models.staff import StaffMember
from app.services.calendar.base import BookingRequest, CalendarSlot
from app.services.calendar.registry import get_provider_by_connection_id
from app.services.staff_scheduling import list_active_staff, provider_for_staff

logger = logging.getLogger(__name__)


def _aware(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def parse_range_bound(value: str, end_of_day: bool = False) -> datetime:
    raw = value.strip()
    if len(raw) == 10:
        dt = datetime.fromisoformat(raw)
        if end_of_day:
            dt = dt.replace(hour=23, minute=59, second=59)
        return dt.replace(tzinfo=timezone.utc)
    dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    return _aware(dt)


async def aggregate_master_calendar(
    db: AsyncSession,
    workspace: Workspace,
    start: datetime,
    end: datetime,
    staff_id: str | None = None,
) -> dict[str, Any]:
    start = _aware(start)
    end = _aware(end)

    staff_rows = await list_active_staff(db, workspace.id)
    staff_by_id = {s.id: s for s in staff_rows}
    if staff_id:
        staff_rows = [s for s in staff_rows if s.id == staff_id]
        if not staff_rows:
            staff = await db.get(StaffMember, staff_id)
            if staff and staff.workspace_id == workspace.id:
                staff_rows = [staff]
                staff_by_id[staff.id] = staff

    booking_filters = [
        Booking.workspace_id == workspace.id,
        Booking.scheduled_for >= start,
        Booking.scheduled_for <= end,
    ]
    if staff_id:
        booking_filters.append(Booking.staff_member_id == staff_id)

    result = await db.execute(
        select(Booking).where(*booking_filters).order_by(Booking.scheduled_for.asc())
    )
    events: list[dict[str, Any]] = []
    for booking in result.scalars().all():
        staff = staff_by_id.get(booking.staff_member_id) if booking.staff_member_id else None
        bstart = _aware(booking.scheduled_for)
        bend = bstart + timedelta(minutes=booking.duration_minutes or 30)
        events.append(
            {
                "id": booking.id,
                "kind": "booking",
                "source": "reachai",
                "status": booking.status or "confirmed",
                "start": bstart.isoformat(),
                "end": bend.isoformat(),
                "staff_id": booking.staff_member_id,
                "staff_name": (staff.name if staff else booking.staff_name),
                "staff_color": staff.color if staff else None,
                "staff_role": staff.role if staff else None,
                "service_name": booking.service_name,
                "customer_name": booking.customer_name,
                "customer_email": booking.customer_email,
                "duration_minutes": booking.duration_minutes,
                "event_uri": booking.event_uri,
                "master_event_uri": booking.master_event_uri,
                "calendar_connection_id": booking.calendar_connection_id,
            }
        )

    busy_blocks: list[dict[str, Any]] = []
    targets = staff_rows if staff_rows else []
    for staff in targets:
        try:
            provider = await provider_for_staff(db, workspace, staff)
            windows = await provider.list_busy_blocks(start, end)
        except Exception as exc:
            logger.info("Busy-block fetch failed for staff %s: %s", staff.id, exc)
            continue
        for bstart, bend in windows:
            # Skip windows already represented by a ReachAI booking for this staff.
            overlap = False
            for event in events:
                if event.get("staff_id") != staff.id:
                    continue
                estart = datetime.fromisoformat(event["start"])
                eend = datetime.fromisoformat(event["end"])
                if bstart < eend and estart < bend:
                    overlap = True
                    break
            if overlap:
                continue
            busy_blocks.append(
                {
                    "id": f"busy-{staff.id}-{bstart.isoformat()}",
                    "kind": "busy",
                    "source": staff.calendar_provider or "external",
                    "status": "busy",
                    "start": _aware(bstart).isoformat(),
                    "end": _aware(bend).isoformat(),
                    "staff_id": staff.id,
                    "staff_name": staff.name,
                    "staff_color": staff.color,
                    "staff_role": staff.role,
                    "service_name": None,
                    "customer_name": None,
                }
            )

    unified = sorted(events + busy_blocks, key=lambda item: item["start"])
    return {
        "workspace_id": workspace.id,
        "workspace_slug": workspace.slug,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "staff_id": staff_id,
        "events": unified,
        "booking_count": len(events),
        "busy_count": len(busy_blocks),
    }


async def mirror_booking_to_master(
    db: AsyncSession,
    workspace: Workspace,
    booking: Booking,
    staff: StaffMember | None,
) -> str | None:
    """Copy a staff booking onto the workspace master calendar when configured.

    Returns the master event id, or None if mirroring is skipped or fails.
    """
    master_connection_id = workspace.master_calendar_connection_id
    if not master_connection_id:
        return None
    staff_connection_id = None
    if staff and staff.calendar_connection_id:
        staff_connection_id = staff.calendar_connection_id
    elif booking.calendar_connection_id:
        staff_connection_id = booking.calendar_connection_id
    if staff_connection_id and staff_connection_id == master_connection_id:
        return None

    try:
        provider = await get_provider_by_connection_id(
            master_connection_id, db, workspace.id
        )
        if not provider:
            return None
        start = _aware(booking.scheduled_for)
        slot = CalendarSlot(
            start=start,
            end=start + timedelta(minutes=booking.duration_minutes or 30),
            service_id=booking.event_type_uri,
            provider_metadata={
                "calendar_id": workspace.master_external_calendar_id or "primary"
            },
        )
        staff_label = staff.name if staff else (booking.staff_name or "Staff")
        confirmation = await provider.create_booking(
            BookingRequest(
                service_id=booking.event_type_uri,
                slot=slot,
                customer_name=booking.customer_name,
                customer_email=booking.customer_email,
                customer_phone=booking.customer_phone,
                notes=f"Master calendar mirror · {staff_label} · {booking.service_name}",
                add_video_conferencing=False,
            )
        )
        booking.master_event_uri = confirmation.booking_id
        return confirmation.booking_id
    except Exception as exc:
        logger.warning(
            "Master calendar sync failed for booking %s workspace %s: %s",
            booking.id,
            workspace.slug,
            exc,
        )
        return None


async def cancel_mirrored_master_event(
    db: AsyncSession, workspace: Workspace, booking: Booking
) -> bool:
    if not booking.master_event_uri or not workspace.master_calendar_connection_id:
        return False
    try:
        provider = await get_provider_by_connection_id(
            workspace.master_calendar_connection_id, db, workspace.id
        )
        if not provider:
            return False
        return await provider.cancel_booking(booking.master_event_uri)
    except Exception as exc:
        logger.warning(
            "Master calendar cancel failed for booking %s: %s", booking.id, exc
        )
        return False


async def cancel_staff_calendar_event(
    db: AsyncSession, booking: Booking
) -> bool:
    if not booking.event_uri:
        return False
    try:
        if booking.calendar_connection_id:
            provider = await get_provider_by_connection_id(
                booking.calendar_connection_id, db, booking.workspace_id
            )
        else:
            provider = None
        if provider:
            return await provider.cancel_booking(booking.event_uri)
        if booking.event_uri.startswith("internal-") or booking.event_uri.startswith("demo-"):
            return True
    except Exception as exc:
        logger.warning("Staff calendar cancel failed for booking %s: %s", booking.id, exc)
    return False
