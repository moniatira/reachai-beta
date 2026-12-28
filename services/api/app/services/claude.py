"""Anthropic Claude wrapper with tool use for the booking assistant.

Implements the agentic tool-calling loop:
1. Send conversation to Claude with available tools
2. If Claude wants to use a tool, execute it and feed result back
3. Loop until Claude returns a final text response

Tools the assistant has:
- list_services: Get bookable services from the connected calendar
- find_available_slots: Get open time slots for a service (24h min advance enforced)
- confirm_booking: Collect customer info, create booking record, send ICS email
- lookup_booking: Find a customer's existing booking by email (for reschedule)
"""
from __future__ import annotations

import base64
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from anthropic import AsyncAnthropic
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.access import is_demo_workspace
from app.core.config import get_settings
from app.models import Workspace, Booking
from app.models.workspace import KnowledgeDocument
from app.prompts.booking import build_system_prompt
from app.models.calendar_connection import CalendarConnection
from app.models.staff import StaffMember
from app.services.calendar.base import BookingRequest, CalendarSlot
from app.services.calendar.registry import (
    get_all_providers_for_workspace,
    get_provider_by_connection_id,
    get_provider_for_workspace,
)
from app.services.master_calendar import (
    cancel_mirrored_master_event,
    cancel_staff_calendar_event,
    mirror_booking_to_master,
)
from app.services.staff_scheduling import (
    assign_staff_for_booking,
    list_active_staff,
    pooled_slots,
    provider_for_staff,
    resolve_staff_member,
    staff_is_free,
    workspace_has_active_staff,
)


logger = logging.getLogger(__name__)
settings = get_settings()
_client = AsyncAnthropic(api_key=settings.anthropic_api_key)

MIN_ADVANCE_HOURS = 24


TOOLS: list[dict] = [
    {
        "name": "list_staff",
        "description": (
            "Get the list of staff members who can take bookings (e.g. stylists, doctors, consultants). "
            "Call this at the start of a booking conversation if the business has multiple people. "
            "If only one staff member is returned, skip asking about staff and go straight to list_services. "
            "If multiple are returned, ask the customer who they'd like to book with before finding slots."
        ),
        "input_schema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "list_services",
        "description": (
            "Get the list of bookable services this business offers. "
            "Call this when the customer asks what's available or before showing slots."
        ),
        "input_schema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "find_available_slots",
        "description": (
            "Find available appointment slots for a specific service within a date range. "
            "Only slots at least 24 hours from now are returned. "
            "Each slot includes a display_time already formatted in the customer's local timezone — "
            "use display_time verbatim when presenting options. "
            "Call list_services first to get service IDs."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "service_id": {
                    "type": "string",
                    "description": "The service ID (URI) from list_services",
                },
                "staff_member_id": {
                    "type": "string",
                    "description": "Staff member ID from list_staff. Omit to get slots across all staff (each slot will include staff_name and staff_member_id).",
                },
                "staff_name": {
                    "type": "string",
                    "description": "Optional staff member name if the customer asked for a specific person.",
                },
                "start_date": {
                    "type": "string",
                    "description": "Search window start in ISO format (e.g. 2026-06-10T00:00:00Z). Defaults to now.",
                },
                "days_ahead": {
                    "type": "integer",
                    "description": "How many days forward to search. Use 7 for 'this week', 14 for 'next two weeks'.",
                    "default": 7,
                },
            },
            "required": ["service_id"],
        },
    },
    {
        "name": "confirm_booking",
        "description": (
            "Confirm an appointment. Creates the booking directly on the connected calendar "
            "(Calendly, Google, or Outlook) and sends the customer a confirmation email with a calendar invite. "
            "The booking is fully done — tell the customer they are booked and a confirmation email is on its way. "
            "You MUST have the customer's name and email before calling this. Phone is encouraged but optional."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "customer_name": {"type": "string", "description": "Customer's full name"},
                "customer_email": {"type": "string", "description": "Customer's email address"},
                "customer_phone": {
                    "type": "string",
                    "description": "Customer's phone number. Use empty string if they declined.",
                },
                "service_id": {
                    "type": "string",
                    "description": "Service ID from list_services",
                },
                "service_name": {"type": "string", "description": "Human-readable service name"},
                "scheduled_for": {
                    "type": "string",
                    "description": "The chosen slot start time in ISO format from find_available_slots",
                },
                "duration_minutes": {
                    "type": "integer",
                    "description": "Appointment duration in minutes (from list_services)",
                },
                "staff_member_id": {
                    "type": "string",
                    "description": "Staff member ID to book with (from list_staff or slot data). Omit to auto-assign using the workspace routing strategy.",
                },
                "staff_name": {
                    "type": "string",
                    "description": "Staff member name if the customer asked for a specific person.",
                },
                "cancel_booking_id": {
                    "type": "string",
                    "description": "For reschedules only: the ID of the old booking to cancel (from lookup_booking)",
                },
            },
            "required": [
                "customer_name", "customer_email", "service_id",
                "service_name", "scheduled_for", "duration_minutes",
            ],
        },
    },
    {
        "name": "lookup_booking",
        "description": (
            "Look up a customer's existing upcoming booking by email. "
            "Use this when a customer wants to reschedule. "
            "Returns booking ID and details needed to cancel and rebook."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "customer_email": {"type": "string", "description": "Customer's email address"},
            },
            "required": ["customer_email"],
        },
    },
]


async def _execute_tool(
    db: AsyncSession,
    workspace: Workspace,
    session_id: str,
    tool_name: str,
    tool_input: dict[str, Any],
    meta: dict,
    user_timezone: str | None = None,
) -> dict[str, Any]:
    """Run a single tool call and return its result for Claude."""
    try:
        if tool_name == "list_staff":
            if is_demo_workspace(workspace):
                return {"staff": [], "note": "Single calendar — no staff selection needed."}
            active_staff = await list_active_staff(db, workspace.id)
            if active_staff:
                return {
                    "staff": [
                        {
                            "staff_member_id": s.id,
                            "name": s.name,
                            "role": s.role,
                            "provider": s.calendar_provider or "internal",
                        }
                        for s in active_staff
                    ]
                }
            result = await db.execute(
                select(CalendarConnection).where(
                    CalendarConnection.workspace_id == workspace.id,
                    CalendarConnection.active.is_(True),
                ).order_by(CalendarConnection.staff_name.nullslast(), CalendarConnection.created_at)
            )
            connections = result.scalars().all()
            if len(connections) <= 1:
                return {"staff": [], "note": "Single calendar — no staff selection needed."}
            return {
                "staff": [
                    {
                        "staff_member_id": c.id,
                        "name": c.staff_name or c.account_email or f"{c.provider} calendar",
                        "provider": c.provider,
                    }
                    for c in connections
                ]
            }

        if tool_name == "list_services":
            provider = await get_provider_for_workspace(workspace, db)
            if not provider:
                active_staff = await list_active_staff(db, workspace.id)
                if active_staff:
                    provider = await provider_for_staff(db, workspace, active_staff[0])
            if not provider:
                return {"error": "No calendar connected for this workspace."}
            services = await provider.list_services()
            if not services:
                return {"error": "No active services found. The business may not have set up any bookable services yet."}
            return {
                "services": [
                    {
                        "service_id": s.id,
                        "name": s.name,
                        "duration_minutes": s.duration_minutes,
                        "description": (s.description or "")[:200],
                    }
                    for s in services
                ]
            }

        if tool_name == "find_available_slots":
            service_id = tool_input["service_id"]
            staff_member_id = tool_input.get("staff_member_id")
            staff_name = tool_input.get("staff_name")
            start_raw = tool_input.get("start_date")
            days_ahead = tool_input.get("days_ahead", 7)
            try:
                days_ahead = max(1, min(int(days_ahead), 31))
            except (TypeError, ValueError):
                days_ahead = 7

            now = datetime.now(timezone.utc)
            min_start = now + timedelta(hours=MIN_ADVANCE_HOURS)

            if start_raw:
                requested_start = datetime.fromisoformat(start_raw.replace("Z", "+00:00"))
                start = max(requested_start, min_start)
            else:
                start = min_start

            end = start + timedelta(days=days_ahead)

            # Timezone formatter
            tz_obj = None
            tz_label = "UTC"
            if user_timezone:
                try:
                    from zoneinfo import ZoneInfo
                    tz_obj = ZoneInfo(user_timezone)
                    tz_label = user_timezone
                except Exception:
                    pass

            def _fmt_slot(dt: datetime) -> str:
                local = dt.astimezone(tz_obj) if tz_obj else dt
                return local.strftime("%A, %B %d at %I:%M %p") + f" ({tz_label})"

            has_staff = await workspace_has_active_staff(db, workspace.id)
            if has_staff:
                pooled = await pooled_slots(
                    db,
                    workspace,
                    service_id,
                    start,
                    end,
                    staff_member_id=staff_member_id,
                    staff_name=staff_name,
                    max_slots=10,
                )
                pooled = [s for s in pooled if s["start"] >= min_start]
                if not pooled:
                    return {
                        "slots": [],
                        "note": (
                            f"No openings found in the next {days_ahead} days "
                            f"(minimum 24h advance notice required). Try a wider range."
                        ),
                    }
                return {
                    "timezone": tz_label,
                    "slots": [
                        {
                            "display_time": _fmt_slot(s["start"]),
                            "start_time": s["start_time"],
                            "end_time": s["end_time"],
                            "staff_name": s.get("staff_name"),
                            "staff_member_id": s.get("staff_member_id"),
                        }
                        for s in pooled
                    ],
                }

            if staff_member_id:
                # Single staff member requested
                provider = await get_provider_by_connection_id(
                    staff_member_id, db, workspace.id
                )
                if not provider:
                    return {"error": f"Staff member {staff_member_id} not found or disconnected."}
                slots = await provider.find_available_slots(service_id, start, end, max_slots=10)
                slots = [s for s in slots if s.start >= min_start]

                # Look up the staff name for display
                conn_result = await db.execute(
                    select(CalendarConnection).where(
                        CalendarConnection.id == staff_member_id,
                        CalendarConnection.workspace_id == workspace.id,
                    )
                )
                conn = conn_result.scalar_one_or_none()
                staff_label = (conn.staff_name or conn.account_email) if conn else None

                if not slots:
                    return {
                        "slots": [],
                        "note": (
                            f"No openings found in the next {days_ahead} days "
                            f"(minimum 24h advance notice required). Try a wider range."
                        ),
                    }
                return {
                    "timezone": tz_label,
                    "slots": [
                        {
                            "display_time": _fmt_slot(s.start),
                            "start_time": s.start.isoformat(),
                            "end_time": s.end.isoformat(),
                            "staff_name": staff_label,
                            "staff_member_id": staff_member_id,
                        }
                        for s in slots
                    ],
                }
            else:
                # Multi-staff or single provider — aggregate across all connections
                all_providers = await get_all_providers_for_workspace(workspace, db)
                if not all_providers:
                    if is_demo_workspace(workspace):
                        return {"error": "No calendar connected for this workspace."}
                    return {"error": "No calendar connected for this workspace."}

                combined = []
                for conn, provider in all_providers:
                    try:
                        slots = await provider.find_available_slots(
                            service_id, start, end, max_slots=5
                        )
                        slots = [s for s in slots if s.start >= min_start]
                        staff_label = conn.staff_name or conn.account_email or f"{conn.provider} calendar"
                        for s in slots:
                            combined.append({
                                "display_time": _fmt_slot(s.start),
                                "start_time": s.start.isoformat(),
                                "end_time": s.end.isoformat(),
                                "staff_name": staff_label if len(all_providers) > 1 else None,
                                "staff_member_id": conn.id if len(all_providers) > 1 else None,
                            })
                    except Exception as e:
                        logger.warning("Slot fetch failed for connection %s: %s", conn.id, e)

                # Sort by start time, cap at 10
                combined.sort(key=lambda x: x["start_time"])
                combined = combined[:10]

                # Remove staff fields if single provider (cleaner output)
                if len(all_providers) == 1:
                    for s in combined:
                        s.pop("staff_name", None)
                        s.pop("staff_member_id", None)

                if not combined:
                    return {
                        "slots": [],
                        "note": (
                            f"No openings found in the next {days_ahead} days "
                            f"(minimum 24h advance notice required). Try a wider range."
                        ),
                    }
                return {"timezone": tz_label, "slots": combined}

        if tool_name == "confirm_booking":
            customer_name = tool_input["customer_name"]
            customer_email = tool_input["customer_email"]
            customer_phone = tool_input.get("customer_phone") or None
            if customer_phone and not customer_phone.strip():
                customer_phone = None

            service_id = tool_input["service_id"]
            service_name = tool_input["service_name"]
            scheduled_for_str = tool_input["scheduled_for"]
            duration_minutes = int(tool_input["duration_minutes"])
            cancel_booking_id = tool_input.get("cancel_booking_id")
            staff_member_id = tool_input.get("staff_member_id")
            staff_name = tool_input.get("staff_name")

            try:
                scheduled_for = datetime.fromisoformat(
                    scheduled_for_str.replace("Z", "+00:00")
                )
            except ValueError:
                return {"error": "Invalid scheduled_for format — use ISO 8601 (e.g. 2026-06-10T14:00:00Z)"}

            if scheduled_for.tzinfo is None:
                scheduled_for = scheduled_for.replace(tzinfo=timezone.utc)

            # Enforce 24h advance notice
            if scheduled_for < datetime.now(timezone.utc) + timedelta(hours=MIN_ADVANCE_HOURS):
                return {"error": f"Bookings require at least {MIN_ADVANCE_HOURS} hours advance notice. Please choose a later time."}

            # Cancel old booking if rescheduling
            if cancel_booking_id:
                old = await db.get(Booking, cancel_booking_id)
                if old and old.workspace_id == workspace.id:
                    try:
                        await cancel_staff_calendar_event(db, old)
                        await cancel_mirrored_master_event(db, workspace, old)
                    except Exception as exc:
                        logger.warning("Could not cancel old booking calendars: %s", exc)
                    old.status = "cancelled"
                    logger.info("Cancelled old booking %s for reschedule", cancel_booking_id)

            # Resolve which staff member / provider to use
            booking_staff_name = None
            assigned_staff: StaffMember | None = None
            booking_connection_id = staff_member_id
            has_staff = await workspace_has_active_staff(db, workspace.id)
            provider = None

            if has_staff:
                try:
                    assigned_staff = await assign_staff_for_booking(
                        db,
                        workspace,
                        scheduled_for,
                        duration_minutes,
                        service_id=service_id,
                        staff_member_id=staff_member_id,
                        staff_name=staff_name,
                    )
                except ValueError as exc:
                    return {"error": str(exc)}
                if assigned_staff:
                    if not await staff_is_free(db, assigned_staff.id, scheduled_for, duration_minutes):
                        return {"error": f"{assigned_staff.name} is already booked at that time"}
                    booking_staff_name = assigned_staff.name
                    booking_connection_id = assigned_staff.calendar_connection_id
                    provider = await provider_for_staff(db, workspace, assigned_staff)
            elif staff_member_id:
                provider = await get_provider_by_connection_id(
                    staff_member_id, db, workspace.id
                )
                conn_result = await db.execute(
                    select(CalendarConnection).where(
                        CalendarConnection.id == staff_member_id,
                        CalendarConnection.workspace_id == workspace.id,
                    )
                )
                conn = conn_result.scalar_one_or_none()
                if conn:
                    booking_staff_name = conn.staff_name or conn.account_email
            else:
                provider = await get_provider_for_workspace(workspace, db)

            join_url = None
            conf = None

            if provider:
                try:
                    slot = CalendarSlot(
                        start=scheduled_for,
                        end=scheduled_for + timedelta(minutes=duration_minutes),
                        service_id=service_id,
                        provider_metadata={},
                    )
                    req = BookingRequest(
                        service_id=service_id,
                        slot=slot,
                        customer_name=customer_name,
                        customer_email=customer_email,
                        customer_phone=customer_phone,
                    )
                    conf = await provider.create_booking(req)
                    if conf.join_url:
                        join_url = conf.join_url
                except Exception as e:
                    logger.error(
                        "Provider create_booking failed (provider=%s workspace=%s): %s",
                        getattr(provider, "PROVIDER_NAME", "unknown"),
                        workspace.slug,
                        e,
                        exc_info=True,
                    )

            # Capture provider event ID and reschedule URL
            provider_event_id = conf.booking_id if conf else None  # Google event ID or Calendly event URI
            reschedule_url: str | None = None
            if conf and getattr(provider, "PROVIDER_NAME", "") == "calendly":
                reschedule_url = conf.confirmation_url or None

            # Save booking record
            booking = Booking(
                workspace_id=workspace.id,
                session_id=session_id,
                customer_name=customer_name,
                customer_email=customer_email,
                customer_phone=customer_phone,
                event_type_uri=service_id,
                event_uri=provider_event_id,
                service_name=service_name,
                scheduled_for=scheduled_for,
                duration_minutes=duration_minutes,
                staff_name=booking_staff_name,
                calendar_connection_id=booking_connection_id,
                staff_member_id=assigned_staff.id if assigned_staff else None,
                status="confirmed",
            )
            db.add(booking)
            await db.flush()
            await mirror_booking_to_master(db, workspace, booking, assigned_staff)

            # Reschedule URL for email: from Calendly API response, or service lookup for Google/Outlook
            chat_url = workspace.website_url or None
            if not reschedule_url and not is_demo_workspace(workspace):
                try:
                    _provider = await get_provider_for_workspace(workspace, db)
                    if _provider:
                        _services = await _provider.list_services()
                        _svc = next((s for s in _services if s.id == service_id), None)
                        if _svc and _svc.booking_url:
                            reschedule_url = _svc.booking_url
                except Exception:
                    pass

            # Propagate booking metadata back to the session
            meta["booked"] = True
            meta["customer_name"] = customer_name
            meta["customer_email"] = customer_email
            meta["customer_phone"] = customer_phone

            # Send confirmation email with .ics (skipped for the public demo)
            email_sent = False
            if is_demo_workspace(workspace):
                return {
                    "booking_confirmed": True,
                    "booking_id": booking.id,
                    "service": service_name,
                    "scheduled_for": scheduled_for.isoformat(),
                    "duration_minutes": duration_minutes,
                    "confirmation_email_sent": False,
                    "demo": True,
                    "note": (
                        "This is a simulated demo booking. No real appointment "
                        "was reserved and no confirmation email was sent."
                    ),
                }
            try:
                from app.services.email_templates import booking_confirmation_email
                from app.services.resend_client import send_email

                subject, html, text, ics_bytes = booking_confirmation_email(
                    customer_name=customer_name,
                    service_name=service_name,
                    business_name=workspace.name,
                    business_email=workspace.owner_email,
                    scheduled_for=scheduled_for,
                    duration_minutes=duration_minutes,
                    reschedule_url=reschedule_url,
                    chat_url=chat_url,
                )
                await send_email(
                    to=customer_email,
                    subject=subject,
                    html=html,
                    text=text,
                    reply_to=workspace.owner_email,
                    attachments=[{
                        "filename": "appointment.ics",
                        "content": base64.b64encode(ics_bytes).decode("ascii"),
                    }],
                )
                email_sent = True
            except Exception as e:
                logger.warning("Failed to send booking confirmation email: %s", e)

            result: dict[str, Any] = {
                "booking_confirmed": True,
                "booking_id": booking.id,
                "service": service_name,
                "scheduled_for": scheduled_for.isoformat(),
                "duration_minutes": duration_minutes,
                "confirmation_email_sent": email_sent,
            }
            if join_url:
                result["video_link"] = join_url
            return result

        if tool_name == "lookup_booking":
            customer_email = tool_input["customer_email"]
            now = datetime.now(timezone.utc)

            result_rows = await db.execute(
                select(Booking)
                .where(
                    Booking.workspace_id == workspace.id,
                    Booking.customer_email == customer_email,
                    Booking.scheduled_for >= now,
                )
                .order_by(Booking.scheduled_for.asc())
                .limit(1)
            )
            booking = result_rows.scalar_one_or_none()

            if not booking:
                return {
                    "booking": None,
                    "note": f"No upcoming booking found for {customer_email} at this business.",
                }
            return {
                "booking": {
                    "id": booking.id,
                    "service_name": booking.service_name,
                    "service_id": booking.event_type_uri,
                    "scheduled_for": booking.scheduled_for.isoformat(),
                    "duration_minutes": booking.duration_minutes,
                    "customer_name": booking.customer_name,
                    "customer_email": booking.customer_email,
                    "customer_phone": booking.customer_phone or "",
                    "staff_name": booking.staff_name or None,
                    "staff_member_id": booking.staff_member_id or booking.calendar_connection_id or None,
                }
            }

        return {"error": f"Unknown tool: {tool_name}"}

    except Exception as e:
        logger.exception("Tool %s raised an exception", tool_name)
        return {"error": f"Unexpected error in {tool_name}: {str(e)}"}


async def chat_turn(
    db: AsyncSession,
    workspace: Workspace,
    session_id: str,
    messages: list[dict],
    user_message: str,
    user_timezone: str | None = None,
) -> tuple[str, list[dict], dict]:
    """Process one user turn through Claude with tool use loop.

    Returns:
        (assistant_reply_text, updated_messages_list, meta)

    meta keys set by confirm_booking:
        booked, customer_name, customer_email, customer_phone
    """
    messages = messages + [{"role": "user", "content": user_message}]
    meta: dict = {}

    # Load knowledge base docs
    kb_result = await db.execute(
        select(KnowledgeDocument)
        .where(KnowledgeDocument.workspace_id == workspace.id)
        .order_by(KnowledgeDocument.created_at)
    )
    kb_docs = [
        {"source_name": d.source_name, "content": d.content}
        for d in kb_result.scalars()
    ]
    system = build_system_prompt(workspace, knowledge_docs=kb_docs if kb_docs else None, user_timezone=user_timezone)

    max_iterations = 8
    for _ in range(max_iterations):
        response = await _client.messages.create(
            model=settings.claude_model,
            max_tokens=1024,
            system=system,
            tools=TOOLS,
            messages=messages,
        )

        if response.stop_reason == "tool_use":
            tool_uses = [b for b in response.content if b.type == "tool_use"]
            tool_results = []
            for tu in tool_uses:
                result = await _execute_tool(
                    db, workspace, session_id, tu.name, dict(tu.input), meta,
                    user_timezone=user_timezone,
                )
                tool_results.append(
                    {"type": "tool_result", "tool_use_id": tu.id, "content": str(result)}
                )

            messages.append({"role": "assistant", "content": [b.model_dump() for b in response.content]})
            messages.append({"role": "user", "content": tool_results})
            continue

        text_blocks = [b.text for b in response.content if b.type == "text"]
        reply = "\n".join(text_blocks).strip()
        messages.append({"role": "assistant", "content": reply})
        return reply, messages, meta

    fallback = "I'm having trouble right now. Could you try again in a moment?"
    messages.append({"role": "assistant", "content": fallback})
    return fallback, messages, meta
