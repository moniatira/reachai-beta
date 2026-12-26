"""Rebrand default accent to ReachAI teal and refresh demo-salon.

Revision ID: 009_rebrand_and_demo
Revises: 008_multi_staff
Create Date: 2026-12-26 00:00:00
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSON


revision = "009_rebrand_and_demo"
down_revision = "008_multi_staff"
branch_labels = None
depends_on = None

TEAL = "#175A74"
LEGACY_PURPLE = "#534AB7"

DEMO_INFO = {
    "business_summary": (
        "Demo Salon is a fictional neighborhood salon used to try ReachAI. "
        "Haircuts, color, and grooming in a relaxed studio. Bookings made here "
        "are simulated and do not reserve a real appointment."
    ),
    "services": [
        {"name": "Haircut", "description": "Cut and finish. 45 min · $65"},
        {"name": "Color & highlights", "description": "Full color or highlights. 2h 30min · $180"},
        {"name": "Beard trim", "description": "Shape and tidy. 30 min · $35"},
        {"name": "Blowout", "description": "Wash and blow-dry. 40 min · $50"},
    ],
    "target_customers": "Anyone trying the ReachAI booking assistant.",
    "unique_value": "A live, simulated salon so visitors can test chat booking end to end.",
    "contact": {
        "email": "hello@reachaiapp.com",
        "phone": "(555) 010-0148",
        "address": "100 Market Street, Suite 4, Demo City",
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
    "demo-haircut": {
        "_manual": True,
        "name": "Haircut",
        "description": "Cut and finish. 45 min · $65",
        "price": "$65",
        "duration_minutes": 45,
    },
    "demo-color": {
        "_manual": True,
        "name": "Color & highlights",
        "description": "Full color or highlights. 2h 30min · $180",
        "price": "$180",
        "duration_minutes": 150,
    },
    "demo-beard": {
        "_manual": True,
        "name": "Beard trim",
        "description": "Shape and tidy. 30 min · $35",
        "price": "$35",
        "duration_minutes": 30,
    },
    "demo-blowout": {
        "_manual": True,
        "name": "Blowout",
        "description": "Wash and blow-dry. 40 min · $50",
        "price": "$50",
        "duration_minutes": 40,
    },
}


def upgrade():
    op.alter_column(
        "workspaces",
        "brand_primary",
        existing_type=sa.String(20),
        server_default=TEAL,
        existing_nullable=False,
    )

    # Workspaces still on the old product default pick up the rebrand.
    # Custom colors chosen by a customer are left unchanged.
    op.execute(
        sa.text(
            "UPDATE workspaces SET brand_primary = :teal "
            "WHERE brand_primary = :legacy"
        ).bindparams(teal=TEAL, legacy=LEGACY_PURPLE)
    )

    bind = op.get_bind()
    existing = bind.execute(
        sa.text("SELECT id FROM workspaces WHERE slug = 'demo-salon'")
    ).fetchone()

    greeting = (
        "Hi! I'm Sarah at Demo Salon. This is a live ReachAI demo — "
        "ask about services, sample times, or try a test booking."
    )

    if existing:
        bind.execute(
            sa.text(
                """
                UPDATE workspaces SET
                    name = 'Demo Salon',
                    industry = 'salon',
                    website_url = 'https://reachaiapp.com/demo.html',
                    owner_email = 'hello@reachaiapp.com',
                    greeting = :greeting,
                    brand_primary = :teal,
                    whitelisted = true,
                    active = true,
                    onboarding_step = 'complete',
                    trial_status = 'active',
                    extracted_business_info = :info,
                    services_config = :services
                WHERE slug = 'demo-salon'
                """
            ).bindparams(
                sa.bindparam("greeting", greeting),
                sa.bindparam("teal", TEAL),
                sa.bindparam("info", DEMO_INFO, type_=JSON),
                sa.bindparam("services", DEMO_SERVICES_CONFIG, type_=JSON),
            )
        )
    else:
        bind.execute(
            sa.text(
                """
                INSERT INTO workspaces (
                    id, slug, name, industry, website_url, owner_email,
                    assistant_name, greeting, tone, brand_primary,
                    whitelisted, active, onboarding_step, trial_status,
                    extracted_business_info, services_config,
                    created_at, updated_at
                ) VALUES (
                    'demo-salon-workspace-0001',
                    'demo-salon',
                    'Demo Salon',
                    'salon',
                    'https://reachaiapp.com/demo.html',
                    'hello@reachaiapp.com',
                    'Sarah',
                    :greeting,
                    'warm',
                    :teal,
                    true,
                    true,
                    'complete',
                    'active',
                    :info,
                    :services,
                    NOW(),
                    NOW()
                )
                """
            ).bindparams(
                sa.bindparam("greeting", greeting),
                sa.bindparam("teal", TEAL),
                sa.bindparam("info", DEMO_INFO, type_=JSON),
                sa.bindparam("services", DEMO_SERVICES_CONFIG, type_=JSON),
            )
        )


def downgrade():
    op.alter_column(
        "workspaces",
        "brand_primary",
        existing_type=sa.String(20),
        server_default=LEGACY_PURPLE,
        existing_nullable=False,
    )
