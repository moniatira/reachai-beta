"""HTML escaping and safe URL helpers for pages and email."""
from __future__ import annotations

import html
from urllib.parse import urlparse

HEX_COLOR_RE = r"^#(?:[0-9A-Fa-f]{3}|[0-9A-Fa-f]{6})$"


def escape_html(value: object | None) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def is_hex_color(value: str | None) -> bool:
    if not value:
        return False
    import re

    return bool(re.fullmatch(HEX_COLOR_RE, value.strip()))


def safe_email_href(url: str | None) -> str | None:
    """Allow https links, plus http localhost for local development."""
    if not url:
        return None
    parsed = urlparse(url.strip())
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "https" and parsed.netloc:
        return url.strip()
    if parsed.scheme == "http" and host in {"localhost", "127.0.0.1"}:
        return url.strip()
    return None
