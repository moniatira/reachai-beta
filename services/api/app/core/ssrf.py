"""SSRF protections for outbound URL fetches."""
from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urljoin, urlparse

import httpx

MAX_REDIRECTS = 3
DEFAULT_MAX_BYTES = 1_000_000
_BLOCKED_HOSTS = {
    "localhost",
    "metadata.google.internal",
    "metadata.google.com",
}


class UnsafeURLError(ValueError):
    """Raised when a URL is not safe to fetch."""


def _is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or ip in ipaddress.ip_network("169.254.0.0/16")
        or ip in ipaddress.ip_network("100.64.0.0/10")
    )


def _resolve_host_ips(hostname: str) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    try:
        infos = socket.getaddrinfo(hostname, None)
    except socket.gaierror as exc:
        raise UnsafeURLError(f"Could not resolve host: {hostname}") from exc
    addresses: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for info in infos:
        raw = info[4][0]
        try:
            addresses.append(ipaddress.ip_address(raw))
        except ValueError:
            continue
    if not addresses:
        raise UnsafeURLError(f"Could not resolve host: {hostname}")
    return addresses


def assert_public_http_url(url: str) -> str:
    """Validate scheme/host and reject private or metadata destinations."""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise UnsafeURLError("Only http and https URLs are allowed")
    if parsed.username or parsed.password:
        raise UnsafeURLError("URLs with credentials are not allowed")
    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise UnsafeURLError("URL is missing a hostname")
    if hostname in _BLOCKED_HOSTS or hostname.endswith(".localhost"):
        raise UnsafeURLError("That host is not allowed")
    try:
        literal = ipaddress.ip_address(hostname)
    except ValueError:
        literal = None
    if literal is not None:
        if _is_blocked_ip(literal):
            raise UnsafeURLError("That address is not allowed")
        return url
    for address in _resolve_host_ips(hostname):
        if _is_blocked_ip(address):
            raise UnsafeURLError("That host resolves to a blocked address")
    return url


async def fetch_public_url(
    url: str,
    *,
    timeout: float = 15.0,
    max_bytes: int = DEFAULT_MAX_BYTES,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    """GET a public URL, validating every redirect hop and capping body size."""
    current = assert_public_http_url(url)
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False, headers=headers) as client:
        for _ in range(MAX_REDIRECTS + 1):
            response = await client.get(current)
            if response.status_code in {301, 302, 303, 307, 308}:
                location = response.headers.get("location")
                if not location:
                    raise UnsafeURLError("Redirect missing Location header")
                current = assert_public_http_url(urljoin(current, location))
                continue
            if len(response.content) > max_bytes:
                raise UnsafeURLError("Response exceeded the maximum allowed size")
            return response
    raise UnsafeURLError("Too many redirects")
