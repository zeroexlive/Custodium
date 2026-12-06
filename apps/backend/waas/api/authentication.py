"""Ninja authentication backends.

- DashboardAuth: revocable bearer token issued at login (token hashed at rest).
- HMACAuth: server-to-server API-key HMAC-SHA256 with timestamp + nonce replay
  protection. On success, ``request.api_key`` and ``request.tenant_context``
  are set. Tenant context is ALWAYS derived here, never from request bodies.
- AnyAuth: dashboard token OR HMAC (for shared read endpoints like registries).
"""
from __future__ import annotations

import time
from typing import Any

from django.conf import settings
from django.db import IntegrityError
from django.utils import timezone
from ninja.security import HttpBearer

from waas.modules.api_credentials.models import ApiKey, UsedNonce
from waas.modules.identity.models import DashboardToken
from waas.security.hmac.signing import verify as hmac_verify
from waas.security.secret_management.crypto import decrypt_secret

# Staff/superuser accounts without TOTP may only reach identity
# self-service (enrolment) until MFA is enabled (Phase 13).
_MFA_ENROLLMENT_PATHS = {
    "/api/v1/me",
    "/api/v1/auth/2fa/setup",
    "/api/v1/auth/2fa/enable",
    "/api/v1/auth/logout",
    "/api/v1/auth/step-up",
    "/api/v1/auth/password/change",
    "/api/v1/auth/sessions",
}


class DashboardAuth(HttpBearer):
    def authenticate(self, request: Any, token: str) -> Any | None:
        user = DashboardToken.resolve(token)
        if user is None:
            return None
        if (
            getattr(settings, "MFA_REQUIRED_FOR_STAFF", True)
            and (user.is_staff or user.is_superuser)
            and not user.totp_enabled
            and request.path not in _MFA_ENROLLMENT_PATHS
            and not request.path.startswith("/api/v1/auth/sessions/")
        ):
            return None
        request.actor = user
        request.dashboard_token = token
        return user


class HMACAuth:
    """Callable Ninja auth backend (not bearer-based)."""

    def __call__(self, request: Any) -> Any | None:
        key_id = request.headers.get("X-Api-Key-Id")
        signature = request.headers.get("X-Signature")
        timestamp = request.headers.get("X-Timestamp")
        nonce = request.headers.get("X-Nonce")
        if not all([key_id, signature, timestamp, nonce]):
            return None
        if not (8 <= len(nonce) <= 128):
            return None
        try:
            ts = int(timestamp)
        except (TypeError, ValueError):
            return None
        if abs(int(time.time()) - ts) > settings.HMAC_TIMESTAMP_WINDOW_SECONDS:
            return None
        try:
            api_key = ApiKey.objects.select_related("project", "project__organization").get(key_id=key_id)
        except ApiKey.DoesNotExist:
            return None
        if not api_key.is_usable:
            return None
        if api_key.ip_allowlist:
            from waas.common.client_ip import client_ip, ip_allowed

            if not ip_allowed(client_ip(request), list(api_key.ip_allowlist)):
                return None
        secret = decrypt_secret(api_key.secret_ciphertext)
        path_with_query = request.get_full_path()
        if not hmac_verify(secret, signature, request.method, path_with_query, str(ts), nonce, request.body):
            return None
        # Replay protection: nonce must be unique per key. Insert AFTER the
        # signature check so attackers cannot burn nonces for valid keys.
        try:
            UsedNonce.objects.create(api_key=api_key, nonce=nonce)
        except IntegrityError:
            return None
        api_key.last_used_at = timezone.now()
        api_key.save(update_fields=["last_used_at"])
        request.api_key = api_key
        request.tenant_context = {
            "organization_id": str(api_key.project.organization_id),
            "project_id": str(api_key.project_id),
            "environment": api_key.project.environment,
            "scopes": list(api_key.scopes),
        }
        return api_key


class AnyAuth:
    """Dashboard bearer token OR machine HMAC — whichever the request carries."""

    def __init__(self) -> None:
        self._dashboard = DashboardAuth()
        self._hmac = HMACAuth()

    def __call__(self, request: Any) -> Any | None:
        authorization = request.headers.get("Authorization", "")
        if authorization.lower().startswith("bearer "):
            return self._dashboard.authenticate(request, authorization.split(" ", 1)[1].strip())
        if request.headers.get("X-Api-Key-Id"):
            return self._hmac(request)
        return None


def require_scopes(request: Any, *scopes: str) -> bool:
    """HMAC-authenticated requests must carry every required scope."""
    granted = set(getattr(request, "tenant_context", {}).get("scopes", []))
    return all(scope in granted for scope in scopes)
