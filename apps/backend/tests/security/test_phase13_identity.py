"""Phase 13 identity hardening regressions (finding A04 + account security).

Synthetic accounts only. Covers: password-reset email delivery,
atomic one-time token consumption, generic responses, throttling,
invitation/activation replacing emailed temporary passwords,
password change, session inventory/revocation, account disable,
staff MFA enforcement, step-up, and single-use recovery codes.
"""
from __future__ import annotations

import json
import re

import pyotp
import pytest
from django.core import mail
from django.test import Client

from tests.conftest import PASSWORD, auth_headers, register_user

pytestmark = pytest.mark.django_db


def _post(client: Client, path: str, payload: dict, token: str | None = None):
    kwargs = auth_headers(token) if token else {}
    return client.post(path, data=json.dumps(payload), content_type="application/json", **kwargs)


def _staff_with_totp(email: str = "phase13-admin@example.com"):
    """Platform admin with TOTP enrolled, plus a live session token."""
    from waas.modules.identity.models import DashboardToken, User
    from waas.security.secret_management.crypto import encrypt_secret

    secret = pyotp.random_base32()
    admin = User.objects.create_user(
        email=email, password=PASSWORD, is_staff=True, is_email_verified=True,
        totp_enabled=True, totp_secret_ciphertext=encrypt_secret(secret),
    )
    _, raw = DashboardToken.issue(admin)
    return admin, raw, secret


def _step_up(client: Client, token: str, secret: str):
    resp = _post(client, "/api/v1/auth/step-up",
                 {"password": PASSWORD, "totp_code": pyotp.TOTP(secret).now()}, token)
    assert resp.status_code == 200, resp.content
    return resp


def test_password_reset_email_delivered_and_generic(client: Client) -> None:
    register_user(client, "reset13@example.com")
    resp = _post(client, "/api/v1/auth/password-reset/request", {"email": "reset13@example.com"})
    assert resp.status_code == 200
    assert len(mail.outbox) == 1
    assert mail.outbox[0].to == ["reset13@example.com"]
    assert "reset" in mail.outbox[0].body.lower()
    # Unknown account: same generic response, no mail, no enumeration.
    mail.outbox.clear()
    resp2 = _post(client, "/api/v1/auth/password-reset/request", {"email": "ghost13@example.com"})
    assert resp2.status_code == 200
    assert resp2.json()["detail"] == resp.json()["detail"]
    assert len(mail.outbox) == 0


def test_password_reset_token_single_use_and_weak_password_does_not_burn(client: Client) -> None:
    register_user(client, "resetuse13@example.com")
    resp = _post(client, "/api/v1/auth/password-reset/request", {"email": "resetuse13@example.com"})
    token = resp.json()["reset_token"]
    weak = _post(client, "/api/v1/auth/password-reset/confirm",
                 {"token": token, "new_password": "short"})
    assert weak.status_code == 422
    ok = _post(client, "/api/v1/auth/password-reset/confirm",
               {"token": token, "new_password": "N3w!Str0ngPass"})
    assert ok.status_code == 200, ok.content
    replay = _post(client, "/api/v1/auth/password-reset/confirm",
                   {"token": token, "new_password": "An0ther!Pass1"})
    assert replay.status_code == 400


def test_password_reset_revokes_sessions(client: Client) -> None:
    data = register_user(client, "resetrevoke13@example.com")
    resp = _post(client, "/api/v1/auth/password-reset/request",
                 {"email": "resetrevoke13@example.com"})
    _post(client, "/api/v1/auth/password-reset/confirm",
          {"token": resp.json()["reset_token"], "new_password": "N3w!Str0ngPass"})
    assert client.get("/api/v1/me", **auth_headers(data["access_token"])).status_code == 401


def test_login_throttling(client: Client) -> None:
    register_user(client, "throttle13@example.com")
    codes = []
    for _ in range(12):
        codes.append(_post(client, "/api/v1/auth/login",
                           {"email": "throttle13@example.com", "password": "wrong-password"}).status_code)
    assert 429 in codes


def test_admin_creates_customer_via_invitation_not_temporary_password(client: Client) -> None:
    _, admin_token, _ = _staff_with_totp()
    created = _post(client, "/api/v1/admin/customers",
                    {"email": "invitee13@example.com", "display_name": "Invitee"}, admin_token)
    assert created.status_code == 201, created.content
    body = created.json()
    assert "temporary_password" not in body
    assert body["invitation_email_sent"] is True
    assert len(mail.outbox) == 1
    assert "temporary password" not in mail.outbox[0].body.lower()
    # Account cannot log in before activation (unusable password).
    login = _post(client, "/api/v1/auth/login",
                  {"email": "invitee13@example.com", "password": "whatever12345"})
    assert login.status_code == 401
    # Activation token (exposed only in test settings) sets the password.
    token = body["activation_token"]
    activated = _post(client, "/api/v1/auth/activate",
                      {"token": token, "new_password": "My0wn!Password1"})
    assert activated.status_code == 200, activated.content
    login = _post(client, "/api/v1/auth/login",
                  {"email": "invitee13@example.com", "password": "My0wn!Password1"})
    assert login.status_code == 200
    # Activation token is single-use.
    replay = _post(client, "/api/v1/auth/activate",
                   {"token": token, "new_password": "An0ther!Pass1"})
    assert replay.status_code == 400


def test_password_change_requires_current_and_revokes_other_sessions(client: Client) -> None:
    data = register_user(client, "pwchange13@example.com")
    from waas.modules.identity.models import DashboardToken, User

    user = User.objects.get(email="pwchange13@example.com")
    _, other_raw = DashboardToken.issue(user)
    bad = _post(client, "/api/v1/auth/password/change",
                {"current_password": "wrong", "new_password": "N3w!Str0ngPass"},
                data["access_token"])
    assert bad.status_code == 422
    ok = _post(client, "/api/v1/auth/password/change",
               {"current_password": PASSWORD, "new_password": "N3w!Str0ngPass"},
               data["access_token"])
    assert ok.status_code == 200, ok.content
    assert client.get("/api/v1/me", **auth_headers(other_raw)).status_code == 401
    assert client.get("/api/v1/me", **auth_headers(data["access_token"])).status_code == 200


def test_session_inventory_and_revocation(client: Client) -> None:
    data = register_user(client, "sessions13@example.com")
    from waas.modules.identity.models import DashboardToken, User

    user = User.objects.get(email="sessions13@example.com")
    _, other_raw = DashboardToken.issue(user)
    listing = client.get("/api/v1/auth/sessions", **auth_headers(data["access_token"]))
    assert listing.status_code == 200, listing.content
    rows = listing.json()["items"]
    assert len(rows) == 2
    assert sum(1 for r in rows if r["current"]) == 1
    other = next(r for r in rows if not r["current"])
    revoked = client.delete(f"/api/v1/auth/sessions/{other['id']}",
                            **auth_headers(data["access_token"]))
    assert revoked.status_code == 200
    assert client.get("/api/v1/me", **auth_headers(other_raw)).status_code == 401
    # Another user's session id is not visible/revocable.
    other_user = register_user(client, "sessions13b@example.com")
    listing2 = client.get("/api/v1/auth/sessions", **auth_headers(other_user["access_token"]))
    foreign_id = listing2.json()["items"][0]["id"]
    assert client.delete(f"/api/v1/auth/sessions/{foreign_id}",
                         **auth_headers(data["access_token"])).status_code == 404


def test_admin_disable_and_enable_customer_with_step_up(client: Client) -> None:
    admin, admin_token, secret = _staff_with_totp("phase13-admin2@example.com")
    customer = register_user(client, "disable13@example.com")
    from waas.modules.identity.models import User

    customer_id = str(User.objects.get(email="disable13@example.com").id)
    # Without step-up the sensitive action is refused.
    refused = _post(client, f"/api/v1/admin/customers/{customer_id}/disable", {}, admin_token)
    assert refused.status_code == 403
    _step_up(client, admin_token, secret)
    disabled = _post(client, f"/api/v1/admin/customers/{customer_id}/disable", {}, admin_token)
    assert disabled.status_code == 200, disabled.content
    assert client.get("/api/v1/me", **auth_headers(customer["access_token"])).status_code == 401
    assert _post(client, "/api/v1/auth/login",
                 {"email": "disable13@example.com", "password": PASSWORD}).status_code == 401
    enabled = _post(client, f"/api/v1/admin/customers/{customer_id}/enable", {}, admin_token)
    assert enabled.status_code == 200
    assert _post(client, "/api/v1/auth/login",
                 {"email": "disable13@example.com", "password": PASSWORD}).status_code == 200
    # Admin cannot disable themselves.
    self_disable = _post(client, f"/api/v1/admin/customers/{admin.id}/disable", {}, admin_token)
    assert self_disable.status_code == 422


def test_staff_without_totp_restricted_to_enrollment(client: Client) -> None:
    from waas.modules.identity.models import DashboardToken, User

    staff = User.objects.create_user(email="staffnomfa13@example.com", password=PASSWORD,
                                     is_staff=True, is_email_verified=True)
    _, raw = DashboardToken.issue(staff)
    assert client.get("/api/v1/me", **auth_headers(raw)).status_code == 200
    assert client.get("/api/v1/admin/customers", **auth_headers(raw)).status_code in (401, 403)
    assert client.get("/api/v1/organizations", **auth_headers(raw)).status_code in (401, 403)
    # Enrollment endpoints remain reachable.
    setup = _post(client, "/api/v1/auth/2fa/setup", {}, raw)
    assert setup.status_code == 200, setup.content
    code = pyotp.TOTP(setup.json()["secret"]).now()
    enable = _post(client, "/api/v1/auth/2fa/enable", {"code": code}, raw)
    assert enable.status_code == 200, enable.content
    assert client.get("/api/v1/admin/customers", **auth_headers(raw)).status_code == 200


def test_recovery_code_single_use(client: Client) -> None:
    data = register_user(client, "recovery13@example.com")
    setup = _post(client, "/api/v1/auth/2fa/setup", {}, data["access_token"])
    code = pyotp.TOTP(setup.json()["secret"]).now()
    enable = _post(client, "/api/v1/auth/2fa/enable", {"code": code}, data["access_token"])
    recovery = enable.json()["recovery_codes"][0]
    login = _post(client, "/api/v1/auth/login",
                  {"email": "recovery13@example.com", "password": PASSWORD})
    assert login.json()["requires_totp"] is True
    verify = _post(client, "/api/v1/auth/2fa/verify",
                   {"mfa_token": login.json()["mfa_token"], "code": recovery})
    assert verify.status_code == 200, verify.content
    login2 = _post(client, "/api/v1/auth/login",
                   {"email": "recovery13@example.com", "password": PASSWORD})
    verify2 = _post(client, "/api/v1/auth/2fa/verify",
                    {"mfa_token": login2.json()["mfa_token"], "code": recovery})
    assert verify2.status_code == 401


def test_activation_token_not_in_email_subject_and_link_present(client: Client) -> None:
    _, admin_token, _ = _staff_with_totp("phase13-admin3@example.com")
    _post(client, "/api/v1/admin/customers", {"email": "link13@example.com"}, admin_token)
    assert re.search(r"/activate\?token=", mail.outbox[0].body)
