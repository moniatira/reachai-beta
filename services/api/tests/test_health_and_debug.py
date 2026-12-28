"""Public health checks and debug/admin route hardening."""


def test_health_returns_minimal_status(client):
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert data["service"] == "reachai-api"
    assert "version" not in data
    assert "timestamp" in data
    assert "env_check" not in data
    blob = str(data).lower()
    assert "calendly" not in blob
    assert "client_id" not in blob
    assert "redirect" not in blob


def test_ping_does_not_expose_oauth_config(client):
    response = client.get("/v1/ping")
    assert response.status_code == 200
    data = response.json()
    assert data == {"status": "ok", "service": "reachai-api"}


def test_debug_config_requires_admin(client):
    response = client.get("/v1/debug/config")
    assert response.status_code == 401


def test_debug_config_with_admin_omits_raw_secrets(client, admin_headers):
    response = client.get("/v1/debug/config", headers=admin_headers)
    assert response.status_code == 200
    data = response.json()
    dumped = str(data)
    assert "calendly_client_id_prefix" not in dumped
    assert "CALENDLY_REDIRECT_URI_value" not in dumped
    assert "raw_CALENDLY" not in dumped


def test_debug_event_types_requires_admin(client):
    response = client.get("/v1/calendar/debug-event-types/demo-salon")
    assert response.status_code in (401, 403)


def test_assign_owner_requires_admin(client):
    response = client.post(
        "/v1/workspaces/demo-salon/assign-owner",
        params={"owner_email": "nobody@example.com"},
    )
    assert response.status_code == 403


def test_clone_requires_admin(client):
    response = client.post(
        "/v1/workspaces/demo-salon/clone",
        params={"to": "other-salon"},
    )
    assert response.status_code == 403


def test_debug_routes_disabled_in_production_by_default():
    from app.core.config import Settings

    strong = {
        "anthropic_api_key": "x",
        "environment": "production",
        "admin_api_key": "prod-admin-key-16",
        "jwt_secret": "prod-jwt-secret-16",
        "session_secret_key": "prod-session-secret",
        "allowed_origins": "https://reachaiapp.com",
    }
    settings = Settings(**strong, debug_endpoints_enabled=None)
    assert settings.debug_routes_enabled is False

    enabled = Settings(**strong, debug_endpoints_enabled=True)
    assert enabled.debug_routes_enabled is True
