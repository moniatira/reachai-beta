"""Lightweight in-memory per-IP / per-route rate limiting."""
from __future__ import annotations

import time
from collections import defaultdict, deque
from threading import Lock

from fastapi import HTTPException, Request, status

_hits: dict[str, deque[float]] = defaultdict(deque)
_lock = Lock()

# Defaults are high enough for normal widget/dashboard use and pytest,
# while still stopping trivial floods from a single client.
ROUTE_LIMITS: dict[str, tuple[int, int]] = {
    "chat": (30, 60),
    "auth_request_link": (8, 60),
    "auth_verify_link": (20, 60),
    "directory_search": (40, 60),
}


def reset_rate_limits() -> None:
    """Clear counters. Used by tests."""
    with _lock:
        _hits.clear()


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip() or "unknown"
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def enforce_rate_limit(request: Request, bucket: str) -> None:
    limit, window = ROUTE_LIMITS[bucket]
    key = f"{bucket}:{client_ip(request)}"
    now = time.monotonic()
    with _lock:
        queue = _hits[key]
        cutoff = now - window
        while queue and queue[0] <= cutoff:
            queue.popleft()
        if len(queue) >= limit:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many requests. Please try again shortly.",
            )
        queue.append(now)
