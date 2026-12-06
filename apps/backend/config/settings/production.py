"""Production settings: fail closed on unsafe configuration (Phase 13, A10).

Every check below refuses to boot rather than degrading silently:
SQLite, wildcard/empty hosts, weak or placeholder secrets, invalid
Fernet key, console email, non-HTTPS dashboard URL, unsafe signer
transport, and untrusted proxy headers are all rejected.
"""
from __future__ import annotations

import ipaddress
import urllib.parse

from .base import *  # noqa: F401,F403
from .base import env

DEBUG = False
EXPOSE_TOKEN_IN_RESPONSE = False


def _fail(message: str) -> None:
    raise RuntimeError(f"Production configuration rejected: {message}")


# --- Secrets ---
if not SECRET_KEY or SECRET_KEY.startswith("dev-only") or "change-me" in SECRET_KEY:  # noqa: F405
    _fail("DJANGO_SECRET_KEY must be set to a real secret")
if len(SECRET_KEY) < 50:  # noqa: F405
    _fail("DJANGO_SECRET_KEY must be at least 50 characters")
if not WAAS_SECRET_ENCRYPTION_KEY:  # noqa: F405
    _fail("WAAS_SECRET_ENCRYPTION_KEY must be set (KMS/Vault-managed)")
try:
    from cryptography.fernet import Fernet

    Fernet(WAAS_SECRET_ENCRYPTION_KEY.encode())  # noqa: F405
except Exception:
    _fail("WAAS_SECRET_ENCRYPTION_KEY is not a valid Fernet key")

# --- Database: PostgreSQL only ---
if DATABASES["default"]["ENGINE"] != "django.db.backends.postgresql":  # noqa: F405
    _fail("DATABASE_URL must point at PostgreSQL in production (SQLite rejected)")

# --- Hosts ---
if not ALLOWED_HOSTS or "*" in ALLOWED_HOSTS:  # noqa: F405
    _fail("DJANGO_ALLOWED_HOSTS must list explicit hosts (no wildcard/empty)")

# --- Email: real delivery required for reset/invitation flows ---
if "console" in EMAIL_BACKEND or "locmem" in EMAIL_BACKEND or "dummy" in EMAIL_BACKEND:  # noqa: F405
    _fail("EMAIL_BACKEND must be a real delivery backend in production")
if not DEFAULT_FROM_EMAIL:  # noqa: F405
    _fail("DEFAULT_FROM_EMAIL must be set in production")

# --- Dashboard links in email must be HTTPS ---
_dashboard = urllib.parse.urlparse(DASHBOARD_BASE_URL)  # noqa: F405
if _dashboard.scheme != "https" or not _dashboard.netloc:
    _fail("DASHBOARD_BASE_URL must be an https URL in production")

# --- Cache/throttling must be shared across instances ---
if not env("REDIS_URL"):
    _fail("REDIS_URL must be set in production (shared throttle/cache state)")
CACHES = {"default": {
    "BACKEND": "django.core.cache.backends.redis.RedisCache",
    "LOCATION": REDIS_URL,  # noqa: F405
}}

# --- Signer transport: only HTTPS with a strong token, when enabled ---
if MPC_SIGNER_ENABLED:  # noqa: F405
    _signer = urllib.parse.urlparse(MPC_SIGNER_URL)  # noqa: F405
    if _signer.scheme != "https" or not _signer.netloc:
        _fail("MPC_SIGNER_URL must be https when MPC_SIGNER_ENABLED is true")
    if len(MPC_SIGNER_TOKEN) < 32:  # noqa: F405
        _fail("MPC_SIGNER_TOKEN must be at least 32 characters when the signer is enabled")
elif MPC_SIGNER_URL and urllib.parse.urlparse(MPC_SIGNER_URL).scheme != "https":  # noqa: F405
    _fail("MPC_SIGNER_URL must be https when set")

# --- Proxy trust: explicit CIDRs only, validated ---
for _cidr in TRUSTED_PROXY_CIDRS:  # noqa: F405
    try:
        ipaddress.ip_network(_cidr, strict=False)
    except ValueError:
        _fail(f"TRUSTED_PROXY_CIDRS entry is not a valid CIDR: {_cidr!r}")

SECURE_SSL_REDIRECT = True
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_HSTS_SECONDS = 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
SECURE_CONTENT_TYPE_NOSNIFF = True
# Trust X-Forwarded-Proto ONLY when the operator declared trusted
# proxies; otherwise a direct client could spoof the scheme.
if TRUSTED_PROXY_CIDRS:  # noqa: F405
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
