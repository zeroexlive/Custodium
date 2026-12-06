"""Phase 13 API/config hardening regressions (A05/A10/A12 + API scope).

Production-settings tests import the settings module in a subprocess
with synthetic env values; no real credentials anywhere.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest
from django.test import Client

from tests.conftest import auth_headers, make_api_key, make_org_project, register_user

pytestmark = pytest.mark.django_db

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _prod_settings(env_extra: dict) -> subprocess.CompletedProcess:
    env = {
        **os.environ,
        "DJANGO_SETTINGS_MODULE": "config.settings.production",
        "DJANGO_SECRET_KEY": "x" * 64,
        "WAAS_SECRET_ENCRYPTION_KEY": "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
        "DJANGO_ALLOWED_HOSTS": "custodium.example.com",
        "DATABASE_URL": "postgres://custodium:synthetic@db.internal:5432/custodium",
        "EMAIL_BACKEND": "django.core.mail.backends.smtp.EmailBackend",
        "DEFAULT_FROM_EMAIL": "no-reply@custodium.example.com",
        "DASHBOARD_BASE_URL": "https://custodium.example.com",
        "REDIS_URL": "redis://redis.internal:6379/0",
        **env_extra,
    }
    return subprocess.run(
        [sys.executable, "-c", "import django; django.setup(); print('OK')"],
        cwd=BACKEND_DIR, env=env, capture_output=True, text=True, timeout=60,
    )


def test_production_settings_accept_valid_synthetic_config() -> None:
    result = _prod_settings({})
    assert result.returncode == 0, result.stderr
    assert "OK" in result.stdout


@pytest.mark.parametrize("env_extra", [
    {"DATABASE_URL": ""},  # SQLite fallback must be rejected
    {"DATABASE_URL": "sqlite:///tmp/x.db"},
    {"DJANGO_ALLOWED_HOSTS": "*"},
    {"DJANGO_ALLOWED_HOSTS": ""},
    {"DJANGO_SECRET_KEY": "short"},
    {"DJANGO_SECRET_KEY": "dev-only-insecure-secret-key-change-me-0123456789"},
    {"WAAS_SECRET_ENCRYPTION_KEY": "not-a-fernet-key"},
    {"WAAS_SECRET_ENCRYPTION_KEY": ""},
    {"EMAIL_BACKEND": "django.core.mail.backends.console.EmailBackend"},
    {"DASHBOARD_BASE_URL": "http://custodium.example.com"},
    {"MPC_SIGNER_ENABLED": "true"},  # enabled without https URL/token
    {"MPC_SIGNER_ENABLED": "true", "MPC_SIGNER_URL": "http://signer.internal:8443",
     "MPC_SIGNER_TOKEN": "t" * 40},
    {"MPC_SIGNER_ENABLED": "true", "MPC_SIGNER_URL": "https://signer.internal:8443",
     "MPC_SIGNER_TOKEN": "short"},
])
def test_production_settings_reject_unsafe_config(env_extra: dict) -> None:
    result = _prod_settings(env_extra)
    assert result.returncode != 0, f"unsafe config accepted: {env_extra}"


def test_correlation_id_echoed_and_on_errors(client: Client) -> None:
    resp = client.get("/api/v1/me", HTTP_X_REQUEST_ID="test-correlation-13")
    assert resp.status_code == 401
    assert resp.headers.get("X-Request-ID") == "test-correlation-13"
    assert resp.json().get("correlation_id") == "test-correlation-13"
    resp2 = client.get("/healthz")
    assert resp2.headers.get("X-Request-ID")


def test_oversized_body_rejected(client: Client) -> None:
    data = register_user(client, "bigbody13@example.com")
    payload = json.dumps({"name": "x" * (2 * 1024 * 1024)})
    resp = client.post("/api/v1/organizations", data=payload,
                       content_type="application/json", **auth_headers(data["access_token"]))
    assert resp.status_code == 413


def test_api_key_rotation_preserves_allowlist_and_expiry(client: Client) -> None:
    data = register_user(client, "rotate13@example.com")
    ctx = make_org_project(client, data["access_token"])
    created = client.post(
        "/api/v1/api-keys",
        data=json.dumps({
            "project_id": ctx["project"]["id"], "name": "server", "scopes": ["read"],
            "ip_allowlist": ["203.0.113.0/24"], "expires_at": "2030-01-01T00:00:00Z",
        }),
        content_type="application/json", **auth_headers(data["access_token"]),
    )
    assert created.status_code == 201, created.content
    key = created.json()
    rotated = client.post(f"/api/v1/api-keys/{key['id']}/rotate",
                          **auth_headers(data["access_token"]))
    assert rotated.status_code == 201, rotated.content
    assert rotated.json()["ip_allowlist"] == ["203.0.113.0/24"]
    assert rotated.json()["expires_at"].startswith("2030-01-01")


def test_api_key_create_rejects_invalid_allowlist_and_past_expiry(client: Client) -> None:
    data = register_user(client, "badkey13@example.com")
    ctx = make_org_project(client, data["access_token"])
    for extra in ({"ip_allowlist": ["not-an-ip"]},
                  {"expires_at": "2020-01-01T00:00:00Z"},
                  {"scopes": []}):
        payload = {"project_id": ctx["project"]["id"], "name": "k", "scopes": ["read"], **extra}
        resp = client.post("/api/v1/api-keys", data=json.dumps(payload),
                           content_type="application/json", **auth_headers(data["access_token"]))
        assert resp.status_code == 422, (extra, resp.content)


def test_cross_tenant_api_key_rotate_revoke_hidden(client: Client) -> None:
    owner = register_user(client, "owner13@example.com")
    ctx = make_org_project(client, owner["access_token"])
    key = make_api_key(client, owner["access_token"], ctx["project"]["id"])
    intruder = register_user(client, "intruder13@example.com")
    assert client.post(f"/api/v1/api-keys/{key['id']}/rotate",
                       **auth_headers(intruder["access_token"])).status_code == 404
    assert client.post(f"/api/v1/api-keys/{key['id']}/revoke",
                       **auth_headers(intruder["access_token"])).status_code == 404


def test_log_redaction_filter() -> None:
    import logging

    from waas.common.logging_filters import RedactingFilter

    record = logging.LogRecord("t", logging.INFO, __file__, 1,
                               "login password=hunter2 token: abc123 secret=xyz ok", (), None)
    assert RedactingFilter().filter(record) is True
    message = record.getMessage()
    assert "hunter2" not in message and "abc123" not in message and "xyz" not in message


def test_client_ip_trusted_proxy_only() -> None:
    from django.test import RequestFactory, override_settings

    from waas.common.client_ip import client_ip

    factory = RequestFactory()
    request = factory.get("/", REMOTE_ADDR="198.51.100.9",
                          HTTP_X_FORWARDED_FOR="203.0.113.7")
    # Untrusted peer: forwarded header ignored.
    with override_settings(TRUSTED_PROXY_CIDRS=[]):
        assert client_ip(request) == "198.51.100.9"
    with override_settings(TRUSTED_PROXY_CIDRS=["198.51.100.0/24"]):
        assert client_ip(request) == "203.0.113.7"
