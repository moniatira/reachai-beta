"""Working-hours helpers for staff schedules and utilization math."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from app.models import Workspace
from app.models.staff import StaffMember

WEEKDAY_KEYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]

DEFAULT_WEEKLY_HOURS: dict[str, list[dict[str, str]]] = {
    "mon": [{"start": "09:00", "end": "18:00"}],
    "tue": [{"start": "09:00", "end": "18:00"}],
    "wed": [{"start": "09:00", "end": "18:00"}],
    "thu": [{"start": "09:00", "end": "18:00"}],
    "fri": [{"start": "09:00", "end": "18:00"}],
    "sat": [],
    "sun": [],
}

DEFAULT_SERVICES = [
    {"id": "default-30min", "name": "30-minute consultation", "duration_minutes": 30},
]


def workspace_timezone(workspace: Workspace | None) -> ZoneInfo:
    name = (workspace.timezone if workspace and workspace.timezone else None) or "UTC"
    try:
        return ZoneInfo(name)
    except Exception:
        return ZoneInfo("UTC")


def resolve_weekly_hours(
    staff: StaffMember | None, workspace: Workspace | None
) -> dict[str, list[dict[str, str]]]:
    if staff and staff.weekly_hours:
        return _normalize_hours(staff.weekly_hours)
    if workspace and workspace.weekly_hours:
        return _normalize_hours(workspace.weekly_hours)
    return {k: list(v) for k, v in DEFAULT_WEEKLY_HOURS.items()}


def _normalize_hours(raw: Any) -> dict[str, list[dict[str, str]]]:
    hours: dict[str, list[dict[str, str]]] = {k: [] for k in WEEKDAY_KEYS}
    if not isinstance(raw, dict):
        return {k: list(v) for k, v in DEFAULT_WEEKLY_HOURS.items()}
    aliases = {
        "monday": "mon",
        "tuesday": "tue",
        "wednesday": "wed",
        "thursday": "thu",
        "friday": "fri",
        "saturday": "sat",
        "sunday": "sun",
    }
    for key, windows in raw.items():
        day = aliases.get(str(key).lower(), str(key).lower()[:3])
        if day not in hours:
            continue
        if not windows:
            hours[day] = []
            continue
        cleaned = []
        for window in windows:
            if not isinstance(window, dict):
                continue
            start = str(window.get("start") or "")
            end = str(window.get("end") or "")
            if start and end:
                cleaned.append({"start": start, "end": end})
        hours[day] = cleaned
    return hours


def _parse_hhmm(value: str) -> tuple[int, int]:
    parts = value.split(":")
    hour = int(parts[0])
    minute = int(parts[1]) if len(parts) > 1 else 0
    return hour, minute


def iter_working_windows(
    start: datetime,
    end: datetime,
    weekly_hours: dict[str, list[dict[str, str]]],
    tz: ZoneInfo,
) -> list[tuple[datetime, datetime]]:
    """Return timezone-aware working windows overlapping [start, end)."""
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)

    windows: list[tuple[datetime, datetime]] = []
    cursor = start.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0)
    local_end = end.astimezone(tz)
    while cursor < local_end:
        day_key = WEEKDAY_KEYS[cursor.weekday()]
        for window in weekly_hours.get(day_key) or []:
            sh, sm = _parse_hhmm(window["start"])
            eh, em = _parse_hhmm(window["end"])
            w_start = cursor.replace(hour=sh, minute=sm)
            w_end = cursor.replace(hour=eh, minute=em)
            utc_start = w_start.astimezone(timezone.utc)
            utc_end = w_end.astimezone(timezone.utc)
            clipped_start = max(utc_start, start)
            clipped_end = min(utc_end, end)
            if clipped_start < clipped_end:
                windows.append((clipped_start, clipped_end))
        cursor = cursor + timedelta(days=1)
    return windows


def generate_slots_from_hours(
    start: datetime,
    end: datetime,
    slot_minutes: int,
    weekly_hours: dict[str, list[dict[str, str]]],
    tz: ZoneInfo,
) -> list[tuple[datetime, datetime]]:
    slots: list[tuple[datetime, datetime]] = []
    for window_start, window_end in iter_working_windows(start, end, weekly_hours, tz):
        cursor = window_start
        delta = timedelta(minutes=slot_minutes)
        while cursor + delta <= window_end:
            slots.append((cursor, cursor + delta))
            cursor = cursor + delta
    return slots


def available_minutes_in_range(
    start: datetime,
    end: datetime,
    weekly_hours: dict[str, list[dict[str, str]]],
    tz: ZoneInfo,
    daily_capacity_minutes: int | None = None,
) -> int:
    """Sum working minutes in range, optionally capped per local day."""
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)

    total = 0
    cursor = start.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0)
    local_end = end.astimezone(tz)
    while cursor < local_end:
        day_start = max(start, cursor.astimezone(timezone.utc))
        next_day = (cursor + timedelta(days=1)).astimezone(timezone.utc)
        day_end = min(end, next_day)
        day_minutes = 0
        for window_start, window_end in iter_working_windows(
            day_start, day_end, weekly_hours, tz
        ):
            day_minutes += int((window_end - window_start).total_seconds() // 60)
        if daily_capacity_minutes is not None:
            day_minutes = min(day_minutes, max(0, daily_capacity_minutes))
        total += day_minutes
        cursor = cursor + timedelta(days=1)
    return total


def derived_daily_capacity_minutes(
    staff: StaffMember | None, workspace: Workspace | None
) -> int:
    if staff and staff.daily_capacity_minutes is not None:
        return staff.daily_capacity_minutes
    hours = resolve_weekly_hours(staff, workspace)
    # Use the longest configured weekday as the derived daily capacity.
    longest = 0
    for windows in hours.values():
        day_total = 0
        for window in windows:
            sh, sm = _parse_hhmm(window["start"])
            eh, em = _parse_hhmm(window["end"])
            day_total += (eh * 60 + em) - (sh * 60 + sm)
        longest = max(longest, day_total)
    return longest
