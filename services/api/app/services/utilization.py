"""Staff utilization metrics for a workspace or owner portfolio."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Booking, Workspace
from app.models.staff import StaffMember
from app.services.master_calendar import parse_range_bound
from app.services.staff_hours import (
    available_minutes_in_range,
    resolve_weekly_hours,
    workspace_timezone,
)
from app.services.staff_scheduling import next_open_slot_for_staff

CANCELLED = "cancelled"
COMPLETED = "completed"


def _aware(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _pct(booked: int, available: int) -> float:
    if available <= 0:
        return 0.0
    return round(min(100.0, max(0.0, (booked / available) * 100.0)), 2)


def _is_cancelled(booking: Booking) -> bool:
    return (booking.status or "confirmed") == CANCELLED


def _is_completed(booking: Booking, now: datetime) -> bool:
    if _is_cancelled(booking):
        return False
    if (booking.status or "") == COMPLETED:
        return True
    end = _aware(booking.scheduled_for) + timedelta(minutes=booking.duration_minutes or 0)
    return end <= now


async def utilization_for_workspace(
    db: AsyncSession,
    workspace: Workspace,
    start_date: str,
    end_date: str,
) -> dict[str, Any]:
    start = parse_range_bound(start_date, end_of_day=False)
    end = parse_range_bound(end_date, end_of_day=True)
    now = datetime.now(timezone.utc)
    tz = workspace_timezone(workspace)

    all_staff_result = await db.execute(
        select(StaffMember).where(StaffMember.workspace_id == workspace.id)
    )
    all_staff = list(all_staff_result.scalars().all())
    result = await db.execute(
        select(Booking).where(
            Booking.workspace_id == workspace.id,
            Booking.scheduled_for >= start,
            Booking.scheduled_for <= end,
        )
    )
    bookings = list(result.scalars().all())
    booked_staff_ids = {b.staff_member_id for b in bookings if b.staff_member_id}
    # Active staff plus inactive staff who still have bookings in range.
    staff_rows = [s for s in all_staff if s.is_active or s.id in booked_staff_ids]

    per_staff: list[dict[str, Any]] = []
    daily: dict[str, dict[str, int]] = defaultdict(lambda: {"bookings": 0, "booked_minutes": 0})

    staff_for_metrics = staff_rows or []
    # Solo workspaces still get a workspace rollup with an empty staff list.

    for staff in staff_for_metrics:
        staff_bookings = [b for b in bookings if b.staff_member_id == staff.id]
        active_bookings = [b for b in staff_bookings if not _is_cancelled(b)]
        cancelled = [b for b in staff_bookings if _is_cancelled(b)]
        completed = [b for b in staff_bookings if _is_completed(b, now)]
        booked_minutes = sum(b.duration_minutes or 0 for b in active_bookings)
        hours = resolve_weekly_hours(staff, workspace)
        available = available_minutes_in_range(
            start, end + timedelta(seconds=1), hours, tz, staff.daily_capacity_minutes
        )
        next_slot = await next_open_slot_for_staff(db, workspace, staff)
        per_staff.append(
            {
                "staff_id": staff.id,
                "name": staff.name,
                "role": staff.role,
                "bookings_count": len(staff_bookings),
                "completed_count": len(completed),
                "cancelled_count": len(cancelled),
                "booked_minutes": booked_minutes,
                "available_minutes": available,
                "utilization_pct": _pct(booked_minutes, available),
                "next_open_slot": next_slot,
            }
        )

    # Unassigned bookings (legacy solo workspace) still count in the rollup.
    unassigned = [b for b in bookings if not b.staff_member_id]
    unassigned_active = [b for b in unassigned if not _is_cancelled(b)]

    for booking in bookings:
        if _is_cancelled(booking):
            continue
        day_key = _aware(booking.scheduled_for).date().isoformat()
        daily[day_key]["bookings"] += 1
        daily[day_key]["booked_minutes"] += booking.duration_minutes or 0

    total_booked_minutes = sum(s["booked_minutes"] for s in per_staff) + sum(
        b.duration_minutes or 0 for b in unassigned_active
    )
    total_available = sum(s["available_minutes"] for s in per_staff)
    if not per_staff:
        hours = resolve_weekly_hours(None, workspace)
        total_available = available_minutes_in_range(
            start, end + timedelta(seconds=1), hours, tz, None
        )

    busiest = None
    least = None
    if per_staff:
        busiest = max(per_staff, key=lambda s: (s["booked_minutes"], s["bookings_count"]))
        least = min(per_staff, key=lambda s: (s["booked_minutes"], s["bookings_count"]))

    daily_breakdown = [
        {"date": day, "bookings": vals["bookings"], "booked_minutes": vals["booked_minutes"]}
        for day, vals in sorted(daily.items())
    ]

    return {
        "workspace_id": workspace.id,
        "workspace_slug": workspace.slug,
        "workspace_name": workspace.name,
        "start_date": start_date,
        "end_date": end_date,
        "staff": per_staff,
        "rollup": {
            "total_bookings": len(bookings),
            "total_booked_minutes": total_booked_minutes,
            "total_booked_hours": round(total_booked_minutes / 60.0, 2),
            "total_available_minutes": total_available,
            "overall_utilization_pct": _pct(total_booked_minutes, total_available),
            "busiest_staff": (
                {"staff_id": busiest["staff_id"], "name": busiest["name"]} if busiest else None
            ),
            "least_booked_staff": (
                {"staff_id": least["staff_id"], "name": least["name"]} if least else None
            ),
            "daily_breakdown": daily_breakdown,
        },
    }


async def utilization_for_owner(
    db: AsyncSession,
    workspaces: list[Workspace],
    start_date: str,
    end_date: str,
) -> dict[str, Any]:
    reports = []
    for workspace in workspaces:
        reports.append(await utilization_for_workspace(db, workspace, start_date, end_date))

    total_bookings = sum(r["rollup"]["total_bookings"] for r in reports)
    total_booked_minutes = sum(r["rollup"]["total_booked_minutes"] for r in reports)
    total_available = sum(r["rollup"]["total_available_minutes"] for r in reports)
    return {
        "start_date": start_date,
        "end_date": end_date,
        "workspace_count": len(reports),
        "workspaces": reports,
        "rollup": {
            "total_bookings": total_bookings,
            "total_booked_minutes": total_booked_minutes,
            "total_booked_hours": round(total_booked_minutes / 60.0, 2),
            "total_available_minutes": total_available,
            "overall_utilization_pct": _pct(total_booked_minutes, total_available),
        },
    }
