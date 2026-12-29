"""Application settings loaded from environment variables."""
from functools import lru_cache

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_INSECURE_SECRETS = {"", "change-me-in-production"}
_MIN_PRODUCTION_SECRET_LEN = 16


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", case_sensitive=False, extra="ignore")

    environment: str = "development"
    log_level: str = "INFO"

    database_url: str = "postgresql+asyncpg://reachai:reachai@localhost:5432/reachai"

    anthropic_api_key: str
    claude_model: str = "claude-sonnet-4-6"

    calendly_client_id: str = ""
    calendly_client_secret: str = ""
    calendly_redirect_uri: str = "http://localhost:8000/v1/calendly/callback"
    calendly_api_base: str = "https://api.calendly.com"
    calendly_oauth_base: str = "https://auth.calendly.com"
    calendly_webhook_signing_key: str = ""

    admin_api_key: str = "change-me-in-production"
    session_secret_key: str = "change-me-in-production"

    allowed_origins: str = "*"
    # Email (Resend)
    resend_api_key: str = ""
    from_email: str = "ReachAI <onboarding@resend.dev>"
    # Optional founder inbox for new-workspace signup alerts. Empty disables alerts.
    founder_notify_email: str = ""

    # Auth / sessions
    jwt_secret: str = "change-me-in-production"
    magic_link_base_url: str = "http://localhost:8000/v1/auth/verify-link"
    app_base_url: str = "http://localhost:8000"

    # Google Calendar OAuth (Day 3)
    google_client_id: str = ""
    google_client_secret: str = ""
    google_redirect_uri: str = "http://localhost:8000/v1/google/callback"

    # Outlook / Microsoft Graph OAuth (Day 3)
    outlook_client_id: str = ""
    outlook_client_secret: str = ""
    outlook_redirect_uri: str = "http://localhost:8000/v1/outlook/callback"
    outlook_tenant_id: str = "common"

    # Early access: ReachAI is free, so trial timers must not lock workspaces.
    # Set EARLY_ACCESS_FREE=false only when paid plans and trial enforcement ship.
    early_access_free: bool = True

    # Comma-separated public demo workspace slugs that use the simulated calendar.
    demo_workspace_slugs: str = "demo-salon"

    # When false, /v1/debug/* returns 404 even with a valid admin key.
    # Defaults to enabled outside production.
    debug_endpoints_enabled: bool | None = None

    @property
    def cors_origins(self) -> list[str]:
        origins = [o.strip() for o in self.allowed_origins.split(",") if o.strip()]
        if self.environment == "production":
            return [o for o in origins if o != "*"]
        return origins

    @property
    def debug_routes_enabled(self) -> bool:
        if self.debug_endpoints_enabled is not None:
            return self.debug_endpoints_enabled
        return self.environment != "production"

    @model_validator(mode="after")
    def validate_production_security(self) -> "Settings":
        if self.environment != "production":
            return self
        for env_name, value in (
            ("ADMIN_API_KEY", self.admin_api_key),
            ("JWT_SECRET", self.jwt_secret),
            ("SESSION_SECRET_KEY", self.session_secret_key),
        ):
            if (
                not value
                or value in _INSECURE_SECRETS
                or len(value) < _MIN_PRODUCTION_SECRET_LEN
            ):
                raise ValueError(
                    f"{env_name} must be set to a strong secret of at least "
                    f"{_MIN_PRODUCTION_SECRET_LEN} characters in production"
                )
        origins = [o.strip() for o in self.allowed_origins.split(",") if o.strip()]
        if not origins or "*" in origins:
            raise ValueError("ALLOWED_ORIGINS must be an explicit allowlist in production")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
