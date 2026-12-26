"""Early access must not lock workspaces out after a 14-day trial."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app.core.access import workspace_block_reason
from app.core.config import Settings
from app.models.workspace import CANCELED, TRIAL


def _workspace(**kwargs):
    defaults = dict(
        slug="acme-salon",
        name="Acme Salon",
        trial_status=TRIAL,
        trial_ends_at=datetime.now(timezone.utc) - timedelta(days=1),
    )
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)


def test_early_access_does_not_block_expired_trial(monkeypatch):
    settings = Settings(anthropic_api_key="x", early_access_free=True)
    monkeypatch.setattr("app.core.access.get_settings", lambda: settings)
    assert workspace_block_reason(_workspace()) is None


def test_paid_mode_blocks_expired_trial(monkeypatch):
    settings = Settings(anthropic_api_key="x", early_access_free=False)
    monkeypatch.setattr("app.core.access.get_settings", lambda: settings)
    reason = workspace_block_reason(_workspace())
    assert reason is not None
    assert "not accepting bookings" in reason


def test_paid_mode_blocks_canceled(monkeypatch):
    settings = Settings(anthropic_api_key="x", early_access_free=False)
    monkeypatch.setattr("app.core.access.get_settings", lambda: settings)
    reason = workspace_block_reason(_workspace(trial_status=CANCELED, trial_ends_at=None))
    assert reason is not None


def test_demo_salon_never_blocked(monkeypatch):
    settings = Settings(
        anthropic_api_key="x",
        early_access_free=False,
        demo_workspace_slugs="demo-salon",
    )
    monkeypatch.setattr("app.core.access.get_settings", lambda: settings)
    assert workspace_block_reason(_workspace(slug="demo-salon", trial_status=CANCELED)) is None


def test_chat_allows_demo_during_early_access(client):
    # Covered more thoroughly in test_demo_salon; this asserts the public
    # demo widget is served while early access is the default.
    response = client.get("/v1/widget/demo-salon.js")
    assert response.status_code == 200
