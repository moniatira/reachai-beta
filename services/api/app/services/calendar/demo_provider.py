"""Simulated calendar for the public demo-salon workspace.

Lists a fixed salon menu, returns sample weekday slots, and confirms
bookings without calling Calendly, Google, or Outlook.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Booking
from app.services.calendar.base import (
    BookingConfirmation,
    BookingRequest,
    CalendarProvider,
    CalendarService,
    CalendarSlot,
    slots_overlap,
)
from app.services.demo_workspace import DEMO_SERVICES

# Demo Salon hours are local Eastern Time so sample slots land in daytime
# for the marketing-site audience instead of 09:00 UTC (4:00 AM ET).
SALON_TZ = ZoneInfo("America/New_York")
# Tuesday–Saturday, matching the seeded demo hours.
OPEN_WEEKDAYS = {1, 2, 3, 4, 5}


class DemoCalendarProvider(CalendarProvider):
    PROVIDER_NAME = "demo"

    def __init__(
        self,
        db: AsyncSession | None = None,
        workspace_id: str | None = None,
    ):
        self.db = db
        self.workspace_id = workspace_id

    @property
    def supports_video_conferencing(self) -> bool:
        return False

    @property
    def supports_real_time_booking(self) -> bool:
        return True

    async def list_services(self) -> list[CalendarService]:
        return [
            CalendarService(
                id=s["id"],
                name=s["name"],
                duration_minutes=s["duration_minutes"],
                description=s["description"],
            )
            for s in DEMO_SERVICES
        ]

    async def find_available_slots(
        self,
        service_id: str,
        date_range_start: datetime,
        date_range_end: datetime,
        max_slots: int = 10,
    ) -> list[CalendarSlot]:
        services = await self.list_services()
        service = next((s for s in services if s.id == service_id), services[0])

        start = date_range_start
        end = date_range_end
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        if end.tzinfo is None:
            end = end.replace(tzinfo=timezone.utc)

        busy: list[tuple[datetime, datetime]] = []
        if self.db is not None and self.workspace_id:
            result = await self.db.execute(
                select(Booking).where(
                    Booking.workspace_id == self.workspace_id,
                    Booking.scheduled_for >= start - timedelta(hours=4),
                    Booking.scheduled_for <= end + timedelta(hours=4),
                )
            )
            for booking in result.scalars().all():
                bstart = booking.scheduled_for
                if bstart.tzinfo is None:
                    bstart = bstart.replace(tzinfo=timezone.utc)
                busy.append(
                    (bstart, bstart + timedelta(minutes=booking.duration_minutes or 30))
                )

        candidates = _demo_time_grid(
            start,
            end,
            slot_minutes=service.duration_minutes,
        )

        available: list[CalendarSlot] = []
        for slot_start, slot_end in candidates:
            if slot_start < start or slot_end > end:
                continue
            if any(slots_overlap(slot_start, slot_end, b0, b1) for b0, b1 in busy):
                continue
            available.append(
                CalendarSlot(
                    start=slot_start,
                    end=slot_end,
                    service_id=service.id,
                    provider_metadata={"demo": True},
                )
            )
            if len(available) >= max_slots:
                break
        return available

    async def create_booking(self, request: BookingRequest) -> BookingConfirmation:
        return BookingConfirmation(
            booking_id=f"demo-{uuid.uuid4()}",
            confirmation_url=None,
            join_url=None,
            confirmed_at=datetime.now(timezone.utc),
            requires_customer_confirmation=False,
        )

    async def cancel_booking(self, provider_event_id: str) -> bool:
        return True

    async def health_check(self) -> bool:
        return True


def _demo_time_grid(
    start: datetime,
    end: datetime,
    slot_minutes: int,
    business_hours_start: int = 9,
    business_hours_end: int = 18,
) -> list[tuple[datetime, datetime]]:
    """Build salon-local appointment windows and return them as UTC datetimes."""
    slots: list[tuple[datetime, datetime]] = []
    cursor = start.astimezone(SALON_TZ).replace(minute=0, second=0, microsecond=0)
    local_end = end.astimezone(SALON_TZ)

    while cursor < local_end:
        if cursor.weekday() not in OPEN_WEEKDAYS:
            cursor = (cursor + timedelta(days=1)).replace(
                hour=business_hours_start, minute=0, second=0, microsecond=0
            )
            continue
        if cursor.hour < business_hours_start:
            cursor = cursor.replace(hour=business_hours_start)
            continue
        slot_end_local = cursor + timedelta(minutes=slot_minutes)
        if cursor.hour >= business_hours_end or slot_end_local.hour > business_hours_end or (
            slot_end_local.hour == business_hours_end and slot_end_local.minute > 0
        ):
            cursor = (cursor + timedelta(days=1)).replace(
                hour=business_hours_start, minute=0, second=0, microsecond=0
            )
            continue

        slots.append((cursor.astimezone(timezone.utc), slot_end_local.astimezone(timezone.utc)))
        cursor = slot_end_local

    return slots
