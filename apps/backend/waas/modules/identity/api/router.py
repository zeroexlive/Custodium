from __future__ import annotations

import hashlib
from datetime import timedelta

import pyotp
from django.conf import settings
from django.contrib.auth import authenticate
from django.contrib.auth.password_validation import validate_password
from django.core import signing
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from ninja import Router, Status
from ninja.errors import HttpError

from waas.api.authentication import DashboardAuth
from waas.common.client_ip import client_ip
from waas.common.throttling import hit as throttle_hit
from waas.modules.audit.models import AuditEvent
from waas.modules.identity.api.schemas import (
    ActivateIn,
    AuthOut,
    CustomerCreateIn,
    DetailOut,
    LoginIn,
    PasswordChangeIn,
    PasswordResetConfirmIn,
    PasswordResetRequestIn,
    StepUpIn,
    TokenIn,
    TotpCodeIn,
    TotpVerifyIn,
    UserOut,
    user_out,
)
from waas.modules.identity.models import DashboardToken, OneTimeToken, User
from waas.security.secret_management.crypto import decrypt_secret, encrypt_secret

router = Router(tags=["identity"])
dashboard_auth = DashboardAuth()

_MFA_SALT = "custodium.totp.challenge"
_MFA_MAX_AGE_SECONDS = 300


def _totp_for(user: User) -> pyotp.TOTP | None:
    if not user.totp_secret_ciphertext:
        return None
    return pyotp.TOTP(decrypt_secret(user.totp_secret_ciphertext))


def _recovery_digest(code: str) -> str:
    normalized = code.replace("-", "").replace(" ", "").strip().upper()
    return hashlib.sha256(normalized.encode()).hexdigest()


def _check_totp_or_recovery(user: User, code: str) -> bool:
    """Verify a TOTP code, or atomically consume a recovery code.

    Recovery consumption locks the user row so the same code cannot
    be spent twice by concurrent requests.
    """
    cleaned = (code or "").strip()
    totp = _totp_for(user)
    if totp is not None and cleaned.isdigit() and totp.verify(cleaned, valid_window=1):
        return True
    digest = _recovery_digest(cleaned)
    with transaction.atomic():
        locked = User.objects.select_for_update().get(id=user.id)
        hashes = list(locked.totp_recovery_hashes or [])
        if digest not in hashes:
            return False
        hashes.remove(digest)
        locked.totp_recovery_hashes = hashes
        locked.save(update_fields=["totp_recovery_hashes"])
        user.totp_recovery_hashes = hashes
    return True


def _issue_session(user: User) -> dict:
    _, raw = DashboardToken.issue(user)
    return {
        "access_token": raw,
        "token": raw,
        "user": user_out(user),
        "mfa_enrollment_required": user_out(user)["mfa_enrollment_required"],
    }


def _dashboard_link(path: str, raw_token: str) -> str:
    base = getattr(settings, "DASHBOARD_BASE_URL", "http://localhost:5173").rstrip("/")
    return f"{base}{path}?token={raw_token}"


def _send_account_email(user: User, subject: str, body: str) -> bool:
    from django.core.mail import send_mail

    try:
        send_mail(subject=subject, message=body, from_email=None,
                  recipient_list=[user.email], fail_silently=False)
        return True
    except Exception:  # mail transport is deployment-configured
        return False


def _throttle_or_429(scope: str, identifier: str, limit: int, window: int) -> None:
    if throttle_hit(scope, identifier, limit=limit, window_seconds=window):
        raise HttpError(429, "Too many attempts; try again later")


# ---------------------------------------------------------------------------
# Customer accounts are ADMIN-CREATED ONLY. There is deliberately no
# public registration endpoint. Phase 13: the customer receives an
# invitation/activation link and sets their own password — no
# temporary password is generated, emailed, or returned to the admin.
# ---------------------------------------------------------------------------


def _require_platform_admin(request) -> User:
    user = request.auth
    if user is None or not (user.is_staff or user.is_superuser):
        raise HttpError(
            403,
            "Only the platform owner or a global administrator can manage customer accounts",
        )
    return user


def _require_step_up(request) -> None:
    raw = getattr(request, "dashboard_token", None)
    token = None
    if raw:
        token = DashboardToken.objects.filter(
            token_hash=hashlib.sha256(raw.encode()).hexdigest()
        ).first()
    max_age = int(getattr(settings, "STEP_UP_MAX_AGE_SECONDS", 600))
    if (
        token is None
        or token.step_up_at is None
        or token.step_up_at < timezone.now() - timedelta(seconds=max_age)
    ):
        raise HttpError(403, "Step-up authentication required for this action")


def _issue_invitation(user: User) -> tuple[str, bool]:
    _, raw = OneTimeToken.issue(
        user, OneTimeToken.Purpose.ACTIVATION,
        int(getattr(settings, "ACTIVATION_TOKEN_TTL_HOURS", 72)),
    )
    sent = _send_account_email(
        user,
        "Your Custodium account invitation",
        "Hello,\n\n"
        "A Custodium account has been created for you by the platform team.\n"
        f"Login email: {user.email}\n\n"
        "Set your password to activate your account:\n"
        f"{_dashboard_link('/activate', raw)}\n\n"
        "This link expires and can be used once. After activating, "
        "enable two-factor authentication.\n",
    )
    return raw, sent


@router.post(
    "/admin/customers",
    response={201: dict, 403: dict, 409: dict, 422: dict},
    auth=dashboard_auth,
)
def create_customer(request, payload: CustomerCreateIn):
    admin = _require_platform_admin(request)
    email = payload.email.strip().lower()
    if User.objects.filter(email=email).exists():
        raise HttpError(409, "A user with that email already exists")
    user = User(email=email, display_name=payload.display_name or "")
    user.set_unusable_password()
    # The platform team vouches for the address it registered; the
    # account still cannot log in until activation sets a password.
    user.is_email_verified = True
    user.save()
    raw, email_sent = _issue_invitation(user)
    AuditEvent.record(
        "user.created_by_admin",
        actor_user=admin,
        metadata={
            "customer_id": str(user.id),
            "customer_email": user.email,
            "invitation_email_sent": email_sent,
        },
    )
    result = user_out(user)
    result["invitation_email_sent"] = email_sent
    if getattr(settings, "EXPOSE_TOKEN_IN_RESPONSE", False):
        result["activation_token"] = raw
    return Status(201, result)


@router.get("/admin/customers", response=dict, auth=dashboard_auth)
def list_customers(request):
    _require_platform_admin(request)
    from waas.common.pagination import paginated

    users = User.objects.all().order_by("date_joined")
    return paginated(
        {
            **user_out(u),
            "is_active": u.is_active,
            "date_joined": u.date_joined.isoformat() if u.date_joined else None,
        }
        for u in users
    )


@router.post("/admin/customers/{customer_id}/resend-invitation",
             response={200: dict, 403: dict, 404: dict}, auth=dashboard_auth)
def resend_invitation(request, customer_id: str):
    admin = _require_platform_admin(request)
    user = User.objects.filter(id=customer_id).first()
    if user is None:
        raise HttpError(404, "Customer not found")
    if user.has_usable_password():
        raise HttpError(409, "Account is already activated")
    raw, email_sent = _issue_invitation(user)
    AuditEvent.record("user.invitation_resent", actor_user=admin,
                      metadata={"customer_id": str(user.id),
                                "invitation_email_sent": email_sent})
    result = {"detail": "Invitation resent", "invitation_email_sent": email_sent}
    if getattr(settings, "EXPOSE_TOKEN_IN_RESPONSE", False):
        result["activation_token"] = raw
    return result


@router.post("/admin/customers/{customer_id}/disable",
             response={200: dict, 403: dict, 404: dict, 422: dict}, auth=dashboard_auth)
def disable_customer(request, customer_id: str):
    admin = _require_platform_admin(request)
    _require_step_up(request)
    user = User.objects.filter(id=customer_id).first()
    if user is None:
        raise HttpError(404, "Customer not found")
    if user.id == admin.id:
        raise HttpError(422, "You cannot disable your own account")
    user.is_active = False
    user.save(update_fields=["is_active"])
    DashboardToken.objects.filter(user=user, revoked_at__isnull=True).update(
        revoked_at=timezone.now())
    AuditEvent.record("user.disabled_by_admin", actor_user=admin,
                      metadata={"customer_id": str(user.id)})
    return {"detail": "Account disabled", "is_active": False}


@router.post("/admin/customers/{customer_id}/enable",
             response={200: dict, 403: dict, 404: dict}, auth=dashboard_auth)
def enable_customer(request, customer_id: str):
    admin = _require_platform_admin(request)
    _require_step_up(request)
    user = User.objects.filter(id=customer_id).first()
    if user is None:
        raise HttpError(404, "Customer not found")
    user.is_active = True
    user.save(update_fields=["is_active"])
    AuditEvent.record("user.enabled_by_admin", actor_user=admin,
                      metadata={"customer_id": str(user.id)})
    return {"detail": "Account enabled", "is_active": True}


@router.post("/auth/activate", response=DetailOut, auth=None)
def activate(request, payload: ActivateIn):
    user = OneTimeToken.peek(payload.token, OneTimeToken.Purpose.ACTIVATION)
    if user is None:
        raise HttpError(400, "Invalid or expired activation token")
    try:
        validate_password(payload.new_password, user=user)
    except ValidationError as exc:
        raise HttpError(422, "; ".join(exc.messages)) from exc
    consumed = OneTimeToken.consume(payload.token, OneTimeToken.Purpose.ACTIVATION)
    if consumed is None:
        raise HttpError(400, "Invalid or expired activation token")
    consumed.set_password(payload.new_password)
    consumed.is_email_verified = True
    consumed.save(update_fields=["password", "is_email_verified"])
    DashboardToken.objects.filter(user=consumed, revoked_at__isnull=True).update(
        revoked_at=timezone.now())
    AuditEvent.record("user.activated", actor_user=consumed)
    return {"detail": "Account activated"}


@router.post("/auth/login", response=AuthOut, auth=None)
def login(request, payload: LoginIn):
    email = payload.email.strip().lower()
    _throttle_or_429(
        "login", f"{email}|{client_ip(request)}",
        int(getattr(settings, "LOGIN_THROTTLE_LIMIT", 10)),
        int(getattr(settings, "LOGIN_THROTTLE_WINDOW_SECONDS", 300)),
    )
    user = authenticate(request, username=email, password=payload.password)
    if user is None:
        AuditEvent.record("user.login_failed", metadata={"email": email})
        raise HttpError(401, "Invalid email or password")
    if user.totp_enabled:
        challenge = signing.TimestampSigner(salt=_MFA_SALT).sign_object(
            {"uid": str(user.id)}
        )
        return {
            "access_token": None,
            "token": None,
            "user": user_out(user),
            "requires_totp": True,
            "mfa_token": challenge,
        }
    AuditEvent.record("user.logged_in", actor_user=user)
    return _issue_session(user)


@router.post("/auth/2fa/verify", response=AuthOut, auth=None)
def verify_totp(request, payload: TotpVerifyIn):
    try:
        data = signing.TimestampSigner(salt=_MFA_SALT).unsign_object(
            payload.mfa_token, max_age=_MFA_MAX_AGE_SECONDS
        )
    except signing.BadSignature as exc:
        raise HttpError(401, "Invalid or expired two-factor challenge") from exc
    _throttle_or_429(
        "totp", f"{data.get('uid')}|{client_ip(request)}",
        int(getattr(settings, "TOTP_THROTTLE_LIMIT", 10)),
        int(getattr(settings, "TOTP_THROTTLE_WINDOW_SECONDS", 300)),
    )
    user = User.objects.filter(id=data.get("uid"), is_active=True).first()
    if user is None or not user.totp_enabled:
        raise HttpError(401, "Invalid or expired two-factor challenge")
    if not _check_totp_or_recovery(user, payload.code):
        raise HttpError(401, "Invalid two-factor code")
    AuditEvent.record("user.logged_in", actor_user=user, metadata={"totp": True})
    return _issue_session(user)


@router.post("/auth/2fa/setup", response=dict, auth=dashboard_auth)
def totp_setup(request):
    """Start TOTP enrollment: returns the shared secret ONCE (plus
    its otpauth:// URI). Nothing is enabled until /auth/2fa/enable
    proves possession with a valid code."""
    user = request.auth
    if user.totp_enabled:
        raise HttpError(409, "Two-factor authentication is already enabled; disable it first")
    secret = pyotp.random_base32()
    user.totp_secret_ciphertext = encrypt_secret(secret)
    user.save(update_fields=["totp_secret_ciphertext"])
    return {
        "secret": secret,
        "provisioning_uri": pyotp.TOTP(secret).provisioning_uri(
            name=user.email, issuer_name="Custodium"
        ),
        "enabled": False,
    }


@router.post("/auth/2fa/enable", response=dict, auth=dashboard_auth)
def totp_enable(request, payload: TotpCodeIn):
    user = request.auth
    if user.totp_enabled:
        raise HttpError(409, "Two-factor authentication is already enabled")
    totp = _totp_for(user)
    if totp is None:
        raise HttpError(409, "Run /auth/2fa/setup first")
    if not totp.verify(payload.code.strip(), valid_window=1):
        raise HttpError(422, "Invalid two-factor code")
    import secrets as _secrets

    codes = [
        f"{_secrets.token_hex(2).upper()}-{_secrets.token_hex(2).upper()}"
        for _ in range(8)
    ]
    user.totp_enabled = True
    user.totp_recovery_hashes = [_recovery_digest(c) for c in codes]
    user.save(update_fields=["totp_enabled", "totp_recovery_hashes"])
    AuditEvent.record("user.totp_enabled", actor_user=user)
    # Recovery codes are shown exactly once; only digests are kept.
    return {"enabled": True, "recovery_codes": codes}


@router.post("/auth/2fa/disable", response=dict, auth=dashboard_auth)
def totp_disable(request, payload: TotpCodeIn):
    user = request.auth
    if not user.totp_enabled:
        raise HttpError(409, "Two-factor authentication is not enabled")
    if not _check_totp_or_recovery(user, payload.code):
        raise HttpError(422, "Invalid two-factor code")
    user.totp_enabled = False
    user.totp_secret_ciphertext = None
    user.totp_recovery_hashes = []
    user.save(
        update_fields=["totp_enabled", "totp_secret_ciphertext", "totp_recovery_hashes"]
    )
    AuditEvent.record("user.totp_disabled", actor_user=user)
    return {"enabled": False}


@router.post("/auth/step-up", response=dict, auth=dashboard_auth)
def step_up(request, payload: StepUpIn):
    """Re-authenticate for sensitive actions: password, plus TOTP
    when enabled. Marks the current session as stepped-up."""
    user = request.auth
    _throttle_or_429(
        "step-up", f"{user.id}|{client_ip(request)}",
        int(getattr(settings, "TOTP_THROTTLE_LIMIT", 10)),
        int(getattr(settings, "TOTP_THROTTLE_WINDOW_SECONDS", 300)),
    )
    if not user.check_password(payload.password):
        raise HttpError(422, "Invalid password")
    if user.totp_enabled and not _check_totp_or_recovery(user, payload.totp_code or ""):
        raise HttpError(422, "Invalid two-factor code")
    raw = getattr(request, "dashboard_token", None)
    if raw:
        DashboardToken.objects.filter(
            token_hash=hashlib.sha256(raw.encode()).hexdigest()
        ).update(step_up_at=timezone.now())
    AuditEvent.record("user.step_up", actor_user=user)
    return {"detail": "Step-up authentication complete"}


@router.post("/auth/password/change", response=DetailOut, auth=dashboard_auth)
def password_change(request, payload: PasswordChangeIn):
    user = request.auth
    if not user.check_password(payload.current_password):
        raise HttpError(422, "Current password is incorrect")
    try:
        validate_password(payload.new_password, user=user)
    except ValidationError as exc:
        raise HttpError(422, "; ".join(exc.messages)) from exc
    user.set_password(payload.new_password)
    user.save(update_fields=["password"])
    # Revoke every other session; the current one stays valid.
    raw = getattr(request, "dashboard_token", None)
    others = DashboardToken.objects.filter(user=user, revoked_at__isnull=True)
    if raw:
        others = others.exclude(
            token_hash=hashlib.sha256(raw.encode()).hexdigest())
    others.update(revoked_at=timezone.now())
    AuditEvent.record("user.password_changed", actor_user=user)
    return {"detail": "Password updated"}


@router.get("/auth/sessions", response=dict, auth=dashboard_auth)
def list_sessions(request):
    from waas.common.pagination import paginated

    raw = getattr(request, "dashboard_token", None)
    current_hash = hashlib.sha256(raw.encode()).hexdigest() if raw else ""
    tokens = (
        DashboardToken.objects.filter(user=request.auth, revoked_at__isnull=True,
                                      expires_at__gt=timezone.now())
        .order_by("-created_at")
    )
    return paginated(
        {
            "id": str(t.id),
            "created_at": t.created_at.isoformat(),
            "expires_at": t.expires_at.isoformat(),
            "last_used_at": t.last_used_at.isoformat() if t.last_used_at else None,
            "current": t.token_hash == current_hash,
        }
        for t in tokens
    )


@router.delete("/auth/sessions/{session_id}", response={200: dict, 404: dict},
               auth=dashboard_auth)
def revoke_session(request, session_id: str):
    token = DashboardToken.objects.filter(
        id=session_id, user=request.auth, revoked_at__isnull=True).first()
    if token is None:
        raise HttpError(404, "Session not found")
    token.revoke()
    AuditEvent.record("user.session_revoked", actor_user=request.auth,
                      metadata={"session_id": str(token.id)})
    return {"detail": "Session revoked"}


@router.post("/auth/logout", response=DetailOut, auth=dashboard_auth)
def logout(request):
    raw = getattr(request, "dashboard_token", None)
    if raw:
        token_hash = hashlib.sha256(raw.encode()).hexdigest()
        for entry in DashboardToken.objects.filter(token_hash=token_hash):
            entry.revoke()
    return {"detail": "Logged out"}


@router.get("/me", response=UserOut, auth=dashboard_auth)
def me(request):
    return user_out(request.auth)


@router.post("/auth/verify-email", response=DetailOut, auth=None)
def verify_email(request, payload: TokenIn):
    user = OneTimeToken.consume(payload.token, OneTimeToken.Purpose.EMAIL_VERIFICATION)
    if user is None:
        raise HttpError(400, "Invalid or expired verification token")
    user.is_email_verified = True
    user.save(update_fields=["is_email_verified"])
    AuditEvent.record("user.email_verified", actor_user=user)
    return {"detail": "Email verified"}


@router.post("/auth/password-reset/request", response=DetailOut, auth=None)
def password_reset_request(request, payload: PasswordResetRequestIn):
    # Generic response either way: never reveal whether an account
    # exists, and throttling never changes the response shape.
    result: dict = {"detail": "If an account exists for that email, a reset link has been issued."}
    email = payload.email.strip().lower()
    throttled = throttle_hit(
        "password-reset", f"{email}|{client_ip(request)}",
        limit=int(getattr(settings, "PASSWORD_RESET_THROTTLE_LIMIT", 5)),
        window_seconds=int(getattr(settings, "PASSWORD_RESET_THROTTLE_WINDOW_SECONDS", 3600)),
    )
    if throttled:
        return result
    user = User.objects.filter(email=email, is_active=True).first()
    if user is not None:
        _, raw = OneTimeToken.issue(
            user, OneTimeToken.Purpose.PASSWORD_RESET,
            int(getattr(settings, "PASSWORD_RESET_TOKEN_TTL_HOURS", 2)),
        )
        sent = _send_account_email(
            user,
            "Reset your Custodium password",
            "Hello,\n\n"
            "A password reset was requested for your Custodium account.\n"
            "Set a new password:\n"
            f"{_dashboard_link('/reset-password', raw)}\n\n"
            "This link expires and can be used once. If you did not "
            "request this, ignore this email.\n",
        )
        AuditEvent.record("user.password_reset_requested", actor_user=user,
                          metadata={"email_sent": sent})
        if getattr(settings, "EXPOSE_TOKEN_IN_RESPONSE", False):
            result["reset_token"] = raw
    return result


@router.post("/auth/password-reset/confirm", response=DetailOut, auth=None)
def password_reset_confirm(request, payload: PasswordResetConfirmIn):
    # Validate the new password BEFORE consuming, so a rejected
    # password does not burn the single-use token.
    user = OneTimeToken.peek(payload.token, OneTimeToken.Purpose.PASSWORD_RESET)
    if user is None:
        raise HttpError(400, "Invalid or expired reset token")
    try:
        validate_password(payload.new_password, user=user)
    except ValidationError as exc:
        raise HttpError(422, "; ".join(exc.messages)) from exc
    consumed = OneTimeToken.consume(payload.token, OneTimeToken.Purpose.PASSWORD_RESET)
    if consumed is None:
        raise HttpError(400, "Invalid or expired reset token")
    consumed.set_password(payload.new_password)
    consumed.save(update_fields=["password"])
    DashboardToken.objects.filter(user=consumed, revoked_at__isnull=True).update(
        revoked_at=timezone.now())
    AuditEvent.record("user.password_reset_completed", actor_user=consumed)
    return {"detail": "Password updated"}
