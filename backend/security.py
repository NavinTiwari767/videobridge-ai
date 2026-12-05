"""SSRF protection, URL validation, credential-safe logging, and rate limiting."""

from __future__ import annotations

import ipaddress
import os
import socket
import time
from collections import defaultdict, deque
from urllib.parse import urlparse

BLOCKED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "metadata.google.internal",
    "metadata",
}


def is_disallowed_ip(ip_str: str) -> bool:
    """Return True if IP is loopback, private, link-local (cloud metadata), or reserved."""
    try:
        ip_obj = ipaddress.ip_address(ip_str)
    except ValueError:
        return True
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def validate_video_url(raw_url: str) -> str:
    """Validate remote video URL without modifying or truncating signed query parameters."""
    if not raw_url or not isinstance(raw_url, str):
        raise ValueError("Video URL is required.")

    trimmed = raw_url.strip()
    if not trimmed:
        raise ValueError("Video URL cannot be empty.")

    parsed = urlparse(trimmed)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("Only http:// and https:// video URLs are allowed.")
    if not parsed.hostname:
        raise ValueError("Video URL must include a valid hostname.")
    if parsed.username or parsed.password:
        raise ValueError("URLs with embedded credentials are not allowed.")

    allow_local = os.environ.get("ALLOW_LOCAL_URLS_FOR_TESTS") == "1"
    hostname = parsed.hostname.lower()

    if not allow_local:
        if hostname in BLOCKED_HOSTNAMES or hostname.endswith(".local"):
            raise ValueError("Local or internal hostnames are blocked.")

        try:
            ipaddress.ip_address(hostname)
            if is_disallowed_ip(hostname):
                raise ValueError("Private, loopback, or metadata IP addresses are blocked.")
        except ValueError as exc:
            if "blocked" in str(exc):
                raise
            try:
                addr_info = socket.getaddrinfo(hostname, None)
                for item in addr_info:
                    resolved_ip = item[4][0]
                    if is_disallowed_ip(resolved_ip):
                        raise ValueError(
                            "Target hostname resolves to a restricted internal IP."
                        )
            except socket.gaierror as dns_err:
                raise ValueError(f"Could not resolve hostname '{hostname}'.") from dns_err

    return trimmed


def safe_url_label(raw_url: str) -> str:
    """Return scheme://host/path without query strings so signed credentials are never logged."""
    try:
        parsed = urlparse(raw_url)
        return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    except Exception:
        return "<invalid-url>"


class SlidingWindowRateLimiter:
    """Simple per-IP sliding window rate limiter."""

    def __init__(self, max_requests: int = 60, window_seconds: int = 60) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def check(self, client_key: str) -> bool:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        q = self._hits[client_key]
        while q and q[0] < cutoff:
            q.popleft()
        if len(q) >= self.max_requests:
            return False
        q.append(now)
        return True
