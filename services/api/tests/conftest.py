"""Shared pytest fixtures for the ReachAI API."""
from __future__ import annotations

import os

# Settings and the SQLAlchemy engine are created at import time.
os.environ.setdefault("ANTHROPIC_API_KEY", "test-anthropic-key")
os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://reachai:reachai@localhost:5432/reachai",
)
os.environ.setdefault("ADMIN_API_KEY", "test-admin-key")
os.environ.setdefault("SESSION_SECRET_KEY", "test-session-secret")
os.environ.setdefault("JWT_SECRET", "test-jwt-secret")
os.environ.setdefault("ENVIRONMENT", "development")
os.environ.setdefault("EARLY_ACCESS_FREE", "true")
os.environ.setdefault(
    "CALENDLY_REDIRECT_URI",
    "http://localhost:8000/v1/calendly/callback",
)

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient


@pytest.fixture(scope="session", autouse=True)
def apply_migrations():
    cfg = Config(os.path.join(os.path.dirname(__file__), "..", "alembic.ini"))
    command.upgrade(cfg, "head")


@pytest.fixture
def client():
    from app.main import app

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def admin_headers():
    return {"X-Admin-Key": os.environ["ADMIN_API_KEY"]}
