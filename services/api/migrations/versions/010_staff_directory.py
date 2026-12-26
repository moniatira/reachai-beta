"""Staff members, master calendar sync, utilization fields, and directory opt-in.

Revision ID: 010_staff_directory
Revises: 009_rebrand_and_demo
Create Date: 2026-12-26 00:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = "010_staff_directory"
down_revision = "009_rebrand_and_demo"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "workspaces",
        sa.Column("booking_routing", sa.String(20), nullable=False, server_default="least_booked"),
    )
    op.add_column("workspaces", sa.Column("weekly_hours", sa.JSON(), nullable=True))
    op.add_column("workspaces", sa.Column("timezone", sa.String(64), nullable=True))
    op.add_column(
        "workspaces",
        sa.Column("master_calendar_connection_id", sa.String(36), nullable=True),
    )
    op.add_column(
        "workspaces",
        sa.Column("master_external_calendar_id", sa.String(200), nullable=True),
    )
    op.add_column(
        "workspaces",
        sa.Column("last_assigned_staff_id", sa.String(36), nullable=True),
    )
    op.add_column("workspaces", sa.Column("business_category", sa.String(80), nullable=True))
    op.add_column("workspaces", sa.Column("service_zip_codes", sa.JSON(), nullable=True))
    op.add_column("workspaces", sa.Column("service_radius_miles", sa.Integer(), nullable=True))
    op.add_column(
        "workspaces",
        sa.Column(
            "directory_opt_in",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.create_index("ix_workspaces_business_category", "workspaces", ["business_category"])
    op.create_index("ix_workspaces_directory_opt_in", "workspaces", ["directory_opt_in"])

    op.create_table(
        "staff_members",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "workspace_id",
            sa.String(36),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("role", sa.String(120), nullable=True),
        sa.Column("email", sa.String(200), nullable=True),
        sa.Column("phone", sa.String(40), nullable=True),
        sa.Column("color", sa.String(20), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("weekly_hours", sa.JSON(), nullable=True),
        sa.Column("daily_capacity_minutes", sa.Integer(), nullable=True),
        sa.Column("service_ids", sa.JSON(), nullable=True),
        sa.Column("calendar_provider", sa.String(20), nullable=True),
        sa.Column("calendar_connection_id", sa.String(36), nullable=True),
        sa.Column("external_calendar_id", sa.String(200), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("ix_staff_members_workspace_id", "staff_members", ["workspace_id"])
    op.create_index(
        "ix_staff_members_workspace_active",
        "staff_members",
        ["workspace_id", "is_active"],
    )

    op.add_column(
        "calendar_connections",
        sa.Column("staff_member_id", sa.String(36), nullable=True),
    )
    op.add_column(
        "calendar_connections",
        sa.Column("is_master", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "calendar_connections",
        sa.Column("external_calendar_id", sa.String(200), nullable=True),
    )
    op.create_index(
        "ix_calendar_connections_staff_member_id",
        "calendar_connections",
        ["staff_member_id"],
    )
    op.create_foreign_key(
        "fk_calendar_connections_staff_member",
        "calendar_connections",
        "staff_members",
        ["staff_member_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "fk_staff_members_calendar_connection",
        "staff_members",
        "calendar_connections",
        ["calendar_connection_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.add_column("bookings", sa.Column("staff_member_id", sa.String(36), nullable=True))
    op.add_column(
        "bookings",
        sa.Column("status", sa.String(20), nullable=False, server_default="confirmed"),
    )
    op.add_column("bookings", sa.Column("master_event_uri", sa.String(500), nullable=True))
    op.create_index("ix_bookings_staff_member_id", "bookings", ["staff_member_id"])
    op.create_foreign_key(
        "fk_bookings_staff_member",
        "bookings",
        "staff_members",
        ["staff_member_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade():
    op.drop_constraint("fk_bookings_staff_member", "bookings", type_="foreignkey")
    op.drop_index("ix_bookings_staff_member_id", "bookings")
    op.drop_column("bookings", "master_event_uri")
    op.drop_column("bookings", "status")
    op.drop_column("bookings", "staff_member_id")

    op.drop_constraint(
        "fk_staff_members_calendar_connection", "staff_members", type_="foreignkey"
    )
    op.drop_constraint(
        "fk_calendar_connections_staff_member",
        "calendar_connections",
        type_="foreignkey",
    )
    op.drop_index("ix_calendar_connections_staff_member_id", "calendar_connections")
    op.drop_column("calendar_connections", "external_calendar_id")
    op.drop_column("calendar_connections", "is_master")
    op.drop_column("calendar_connections", "staff_member_id")

    op.drop_index("ix_staff_members_workspace_active", "staff_members")
    op.drop_index("ix_staff_members_workspace_id", "staff_members")
    op.drop_table("staff_members")

    op.drop_index("ix_workspaces_directory_opt_in", "workspaces")
    op.drop_index("ix_workspaces_business_category", "workspaces")
    op.drop_column("workspaces", "directory_opt_in")
    op.drop_column("workspaces", "service_radius_miles")
    op.drop_column("workspaces", "service_zip_codes")
    op.drop_column("workspaces", "business_category")
    op.drop_column("workspaces", "last_assigned_staff_id")
    op.drop_column("workspaces", "master_external_calendar_id")
    op.drop_column("workspaces", "master_calendar_connection_id")
    op.drop_column("workspaces", "timezone")
    op.drop_column("workspaces", "weekly_hours")
    op.drop_column("workspaces", "booking_routing")
