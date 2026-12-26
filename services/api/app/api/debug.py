"""TEMPORARY debug endpoint - remove after beta validation."""
from fastapi import APIRouter, Depends, HTTPException
from app.core.config import get_settings
from app.core.security import require_admin
import os

router = APIRouter(prefix="/v1/debug", tags=["debug"])


def require_debug_mode() -> None:
    """Hide debug routes unless debug mode is enabled."""
    if not get_settings().debug_routes_enabled:
        raise HTTPException(status_code=404, detail="Not found")


@router.get("/config", dependencies=[Depends(require_debug_mode), Depends(require_admin)])
async def show_config():
    s = get_settings()
    return {
        "via_settings": {
            "environment": s.environment,
            "calendly_client_id_present": bool(s.calendly_client_id),
            "calendly_redirect_uri_set": bool(s.calendly_redirect_uri),
            "claude_model": s.claude_model,
            "early_access_free": s.early_access_free,
        },
        "via_os_environ": {
            "CALENDLY_CLIENT_ID_present": "CALENDLY_CLIENT_ID" in os.environ,
            "CALENDLY_REDIRECT_URI_present": "CALENDLY_REDIRECT_URI" in os.environ,
            "ENVIRONMENT_value": os.environ.get("ENVIRONMENT", "NOT_SET"),
        },
        "dotenv_file_exists": os.path.exists(".env"),
    }
