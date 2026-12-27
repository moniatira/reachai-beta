"""Helpers for local-directory zip/category fields."""
from __future__ import annotations

import re
from typing import Any

ZIP_RE = re.compile(r"^\d{5}$")


def normalize_zip_code(value: Any) -> str | None:
    """Return a 5-digit US zip, or None if the value cannot be normalized."""
    if value is None:
        return None
    digits = re.sub(r"\D", "", str(value).strip())
    if len(digits) >= 5:
        candidate = digits[:5]
        if ZIP_RE.match(candidate):
            return candidate
    return None


def normalize_zip_codes(value: Any) -> list[str] | None:
    """Normalize a JSON array or comma-separated zip list.

    Returns None when the caller omitted the field. Returns a (possibly empty)
    list when the field was provided.
    """
    if value is None:
        return None
    if isinstance(value, str):
        parts = re.split(r"[,;\s]+", value)
    elif isinstance(value, (list, tuple)):
        parts = list(value)
    else:
        raise ValueError("service_zip_codes must be a list of zip codes or a comma-separated string")

    normalized: list[str] = []
    for part in parts:
        if part is None or str(part).strip() == "":
            continue
        zip_code = normalize_zip_code(part)
        if zip_code is None:
            raise ValueError(f"Invalid US zip code: {part}")
        if zip_code not in normalized:
            normalized.append(zip_code)
    return normalized


def normalize_category(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip().lower()
    return cleaned or None
