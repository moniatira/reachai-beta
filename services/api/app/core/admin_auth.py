"""Constant-time admin API key checks."""
from __future__ import annotations

import hashlib
import hmac

from app.core.config import get_settings

_INSECURE_ADMIN_KEYS = {"", "change-me-in-production"}


def admin_key_matches(provided: str | None) -> bool:
    """Return True when the provided admin key matches the configured secret."""
    if not provided:
        return False
    configured = get_settings().admin_api_key or ""
    if configured in _INSECURE_ADMIN_KEYS:
        return False
    return hmac.compare_digest(
        hashlib.sha256(provided.encode("utf-8")).digest(),
        hashlib.sha256(configured.encode("utf-8")).digest(),
    )
