"""Cache-backed fixed-window throttling for credential endpoints.

Uses the configured Django cache: production settings require Redis,
so limits hold across instances; development/testing use locmem.
Identifiers are hashed before use as cache keys so raw emails/IPs do
not accumulate in the cache.
"""
from __future__ import annotations

import hashlib

from django.core.cache import cache


def _key(scope: str, identifier: str) -> str:
    digest = hashlib.sha256(identifier.encode()).hexdigest()
    return f"throttle:{scope}:{digest}"


def hit(scope: str, identifier: str, *, limit: int, window_seconds: int) -> bool:
    """Record one attempt. Returns True when the limit is exceeded."""
    key = _key(scope, identifier)
    try:
        count = cache.incr(key)
    except ValueError:
        cache.set(key, 1, timeout=window_seconds)
        count = 1
    return count > limit


def exceeded(scope: str, identifier: str, *, limit: int) -> bool:
    return (cache.get(_key(scope, identifier)) or 0) > limit


def reset(scope: str, identifier: str) -> None:
    cache.delete(_key(scope, identifier))
