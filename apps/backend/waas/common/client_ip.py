"""Proxy-aware client IP resolution.

X-Forwarded-For is honoured ONLY when the immediate peer is inside a
configured trusted-proxy CIDR (settings.TRUSTED_PROXY_CIDRS). An
untrusted peer can never spoof its address through the header, which
is what API-key IP allowlists rely on.
"""
from __future__ import annotations

import ipaddress
from typing import Any

from django.conf import settings


def _in_cidrs(ip: str, cidrs: list[str]) -> bool:
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return False
    for cidr in cidrs:
        try:
            if address in ipaddress.ip_network(cidr, strict=False):
                return True
        except ValueError:
            continue
    return False


def ip_allowed(ip: str, allowlist: list[str]) -> bool:
    """True when ``ip`` matches an allowlist entry (exact IP or CIDR)."""
    if not allowlist:
        return True
    return _in_cidrs(ip, allowlist)


def valid_ip_or_cidr(value: str) -> bool:
    try:
        ipaddress.ip_network(value, strict=False)
        return True
    except ValueError:
        return False


def client_ip(request: Any) -> str:
    remote = request.META.get("REMOTE_ADDR", "") or ""
    trusted = list(getattr(settings, "TRUSTED_PROXY_CIDRS", []) or [])
    if trusted and _in_cidrs(remote, trusted):
        forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
        chain = [part.strip() for part in forwarded.split(",") if part.strip()]
        # Walk from the right: the first address that is not itself a
        # trusted proxy is the client. Entries left of it are claims
        # made by that client and are not trusted.
        for candidate in reversed(chain):
            if not _in_cidrs(candidate, trusted):
                try:
                    ipaddress.ip_address(candidate)
                except ValueError:
                    break
                return candidate
    return remote
