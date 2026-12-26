"""Internal / simulated calendar backed by ReachAI booking records.

Used when a staff member has no external Google, Outlook, or Calendly
calendar connected. Availability is computed from working hours plus
existing local bookings.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Booking, Workspace
from app.models.staff import StaffMember
from app.services.calendar.base import (
    BookingConfirmation,
    BookingRequest,
    CalendarProvider,
    CalendarService,
    CalendarSlot,
    slots_overlap,
)
from app.services.staff_hours import (
    DEFAULT_SERVICES,
    generate_slots_from_hours,
    resolve_weekly_hours,
    workspace_timezone,
)


class InternalCalendarProvider(CalendarProvider):
    PROVIDER_NAME = "internal"

    def __init__(
        self,
        db: AsyncSession | None = None,
        workspace_id: str | None = None,
        staff_member_id: str | None = None,
        workspace: Workspace | None = None,
        staff: StaffMember | None = None,
    ):
        self.db = db
        self.workspace_id = workspace_id or (workspace.id if workspace else None)
        self.staff_member_id = staff_member_id or (staff.id if staff else None)
        self.workspace = workspace
        self.staff = staff

    @property
    def supports_video_conferencing(self) -> bool:
        return False

    @property
    def supports_real_time_booking(self) -> bool:
        return True

    async def _load_context(self) -> tuple[Workspace | None, StaffMember | None]:
        workspace = self.workspace
        staff = self.staff
        if self.db is None:
            return workspace, staff
        if workspace is None and self.workspace_id:
            workspace = await self.db.get(Workspace, self.workspace_id)
            self.workspace = workspace
        if staff is None and self.staff_member_id:
            staff = await self.db.get(StaffMember, self.staff_member_id)
            self.staff = staff
        return workspace, staff

    async def list_services(self) -> list[CalendarService]:
        workspace, _staff = await self._load_context()
        services: list[CalendarService] = []
        config = (workspace.services_config if workspace else None) or {}
        for service_id, raw in config.items():
            if not isinstance(raw, dict):
                continue
            services.append(
                CalendarService(
                    id=str(service_id),
                    name=raw.get("name") or str(service_id),
                    duration_minutes=int(raw.get("duration_minutes") or 30),
                    description=raw.get("description"),
                )
            )
        if services:
            return services
        return [
            CalendarService(
                id=s["id"],
                name=s["name"],
                duration_minutes=s["duration_minutes"],
                description=s.get("description"),
            )
            for s in DEFAULT_SERVICES
        ]

    async def _busy_windows(
        self, start: datetime, end: datetime
    ) -> list[tuple[datetime, datetime]]:
        if self.db is None or not self.workspace_id:
            return []
        filters = [
            Booking.workspace_id == self.workspace_id,
            Booking.scheduled_for >= start - timedelta(hours=12),
            Booking.scheduled_for <= end + timedelta(hours=12),
            or_(Booking.status.is_(None), Booking.status != "cancelled"),
        ]
        if self.staff_member_id:
            filters.append(Booking.staff_member_id == self.staff_member_id)
        result = await self.db.execute(select(Booking).where(*filters))
        busy: list[tuple[datetime, datetime]] = []
        for booking in result.scalars().all():
            bstart = booking.scheduled_for
            if bstart.tzinfo is None:
                bstart = bstart.replace(tzinfo=timezone.utc)
            busy.append((bstart, bstart + timedelta(minutes=booking.duration_minutes or 30)))
        return busy

    async def find_available_slots(
        self,
        service_id: str,
        date_range_start: datetime,
        date_range_end: datetime,
        max_slots: int = 10,
    ) -> list[CalendarSlot]:
        workspace, staff = await self._load_context()
        services = await self.list_services()
        service = next((s for s in services if s.id == service_id), services[0])

        start = date_range_start
        end = date_range_end
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        if end.tzinfo is None:
            end = end.replace(tzinfo=timezone.utc)

        hours = resolve_weekly_hours(staff, workspace)
        tz = workspace_timezone(workspace)
        busy = await self._busy_windows(start, end)
        candidates = generate_slots_from_hours(
            start, end, service.duration_minutes, hours, tz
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
                    provider_metadata={
                        "internal": True,
                        "staff_member_id": self.staff_member_id,
                    },
                )
            )
            if len(available) >= max_slots:
                break
        return available

    async def list_busy_blocks(
        self,
        date_range_start: datetime,
        date_range_end: datetime,
    ) -> list[tuple[datetime, datetime]]:
        start = date_range_start
        end = date_range_end
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        if end.tzinfo is None:
            end = end.replace(tzinfo=timezone.utc)
        return await self._busy_windows(start, end)

    async def create_booking(self, request: BookingRequest) -> BookingConfirmation:
        return BookingConfirmation(
            booking_id=f"internal-{uuid.uuid4()}",
            confirmation_url=None,
            join_url=None,
            confirmed_at=datetime.now(timezone.utc),
            requires_customer_confirmation=False,
        )

    async def cancel_booking(self, provider_event_id: str) -> bool:
        return True

    async def health_check(self) -> bool:
        return True
