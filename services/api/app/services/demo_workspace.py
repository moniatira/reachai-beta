"""Seed and refresh the public demo-salon workspace.

The marketing site embeds demo-salon for live widget testing. This module
keeps that workspace self-contained: ReachAI branding, fictional salon
details, and a simulated booking calendar that does not depend on a live
OAuth token.
"""
from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.branding import (
    DEFAULT_BRAND_PRIMARY,
    DEMO_CONTACT_ADDRESS,
    DEMO_CONTACT_EMAIL,
    DEMO_CONTACT_PHONE,
    DEMO_WORKSPACE_SLUG,
)
from app.core.db import SessionLocal
from app.models import Workspace
from app.models.workspace import ACTIVE, COMPLETE

logger = logging.getLogger(__name__)

DEMO_SERVICES = [
    {
        "id": "demo-haircut",
        "name": "Haircut",
        "duration_minutes": 45,
        "description": "Cut and finish. 45 min · $65",
        "price": "$65",
    },
    {
        "id": "demo-color",
        "name": "Color & highlights",
        "duration_minutes": 150,
        "description": "Full color or highlights. 2h 30min · $180",
        "price": "$180",
    },
    {
        "id": "demo-beard",
        "name": "Beard trim",
        "duration_minutes": 30,
        "description": "Shape and tidy. 30 min · $35",
        "price": "$35",
    },
    {
        "id": "demo-blowout",
        "name": "Blowout",
        "duration_minutes": 40,
        "description": "Wash and blow-dry. 40 min · $50",
        "price": "$50",
    },
]

DEMO_BUSINESS_INFO = {
    "business_summary": (
        "Demo Salon is a fictional neighborhood salon used to try ReachAI. "
        "Haircuts, color, and grooming in a relaxed studio. Bookings made here "
        "are simulated and do not reserve a real appointment."
    ),
    "services": [
        {"name": s["name"], "description": s["description"]} for s in DEMO_SERVICES
    ],
    "target_customers": "Anyone trying the ReachAI booking assistant.",
    "unique_value": "A live, simulated salon so visitors can test chat booking end to end.",
    "contact": {
        "email": DEMO_CONTACT_EMAIL,
        "phone": DEMO_CONTACT_PHONE,
        "address": DEMO_CONTACT_ADDRESS,
    },
    "hours": "Tuesday–Saturday, 9:00 AM – 6:00 PM",
    "pricing_signals": "Haircut $65, Color & highlights $180, Beard trim $35, Blowout $50",
    "faqs": [
        {
            "question": "Is this a real salon?",
            "answer": "No — Demo Salon is a fictional business so you can try ReachAI.",
        },
        {
            "question": "Will I get a real appointment?",
            "answer": "Demo bookings are simulated and do not reserve a real chair.",
        },
    ],
}

DEMO_SERVICES_CONFIG = {
    s["id"]: {
        "_manual": True,
        "name": s["name"],
        "description": s["description"],
        "price": s["price"],
        "duration_minutes": s["duration_minutes"],
    }
    for s in DEMO_SERVICES
}

DEMO_GREETING = (
    "Hi! I'm Sarah at Demo Salon. This is a live ReachAI demo — "
    "ask about services, sample times, or try a test booking."
)


def apply_demo_workspace_fields(workspace: Workspace) -> None:
    """Overwrite public demo fields so the marketing widget stays on-brand."""
    workspace.name = "Demo Salon"
    workspace.industry = "salon"
    workspace.website_url = "https://reachaiapp.com/demo.html"
    workspace.owner_email = DEMO_CONTACT_EMAIL
    workspace.assistant_name = workspace.assistant_name or "Sarah"
    workspace.greeting = DEMO_GREETING
    workspace.tone = workspace.tone or "warm"
    workspace.brand_primary = DEFAULT_BRAND_PRIMARY
    workspace.whitelisted = True
    workspace.active = True
    workspace.onboarding_step = COMPLETE
    workspace.trial_status = ACTIVE
    workspace.extracted_business_info = DEMO_BUSINESS_INFO
    workspace.services_config = DEMO_SERVICES_CONFIG


async def ensure_demo_workspace(db: AsyncSession | None = None) -> Workspace:
    """Create or refresh demo-salon. Safe to call on every startup."""

    async def _run(session: AsyncSession) -> Workspace:
        result = await session.execute(
            select(Workspace).where(Workspace.slug == DEMO_WORKSPACE_SLUG)
        )
        workspace = result.scalar_one_or_none()
        created = workspace is None
        if workspace is None:
            workspace = Workspace(
                slug=DEMO_WORKSPACE_SLUG,
                name="Demo Salon",
                owner_email=DEMO_CONTACT_EMAIL,
            )
            session.add(workspace)
        apply_demo_workspace_fields(workspace)
        await session.commit()
        await session.refresh(workspace)
        logger.info(
            "Demo workspace %s (%s)",
            "created" if created else "refreshed",
            DEMO_WORKSPACE_SLUG,
        )
        return workspace

    if db is not None:
        return await _run(db)

    async with SessionLocal() as session:
        return await _run(session)
