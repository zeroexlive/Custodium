from __future__ import annotations

from ninja import Schema


class CustomerCreateIn(Schema):
    """Platform-admin customer creation. There is NO public
    registration: accounts are created only by the platform owner /
    global administrators. The customer receives an invitation /
    activation link and sets their own password; no temporary
    password is generated or emailed (Phase 13)."""

    email: str
    display_name: str | None = ""


class LoginIn(Schema):
    email: str
    password: str


class UserOut(Schema):
    id: str
    email: str
    display_name: str = ""
    is_email_verified: bool = False
    totp_enabled: bool = False
    is_staff: bool = False
    is_superuser: bool = False
    mfa_enrollment_required: bool = False


class TotpCodeIn(Schema):
    code: str


class TotpVerifyIn(Schema):
    mfa_token: str
    code: str


class AuthOut(Schema):
    # token/access_token are null exactly when requires_totp is
    # true: the login is paused at the two-factor challenge and
    # completes via POST /auth/2fa/verify.
    access_token: str | None = None
    token: str | None = None
    requires_totp: bool = False
    mfa_enrollment_required: bool = False
    mfa_token: str | None = None
    user: UserOut


class TokenIn(Schema):
    token: str


class PasswordResetRequestIn(Schema):
    email: str


class PasswordResetConfirmIn(Schema):
    token: str
    new_password: str


class DetailOut(Schema):
    detail: str
    reset_token: str | None = None
    activation_token: str | None = None


def user_out(user: object) -> dict:
    return {
        "id": str(user.id),  # type: ignore[attr-defined]
        "email": user.email,  # type: ignore[attr-defined]
        "display_name": user.display_name or "",  # type: ignore[attr-defined]
        "is_email_verified": bool(user.is_email_verified),  # type: ignore[attr-defined]
        "totp_enabled": bool(user.totp_enabled),  # type: ignore[attr-defined]
        "is_staff": bool(getattr(user, "is_staff", False)),  # type: ignore[attr-defined]
        "is_superuser": bool(getattr(user, "is_superuser", False)),  # type: ignore[attr-defined]
        "mfa_enrollment_required": bool(
            (getattr(user, "is_staff", False) or getattr(user, "is_superuser", False))
            and not getattr(user, "totp_enabled", False)
        ),
    }


class ActivateIn(Schema):
    token: str
    new_password: str


class PasswordChangeIn(Schema):
    current_password: str
    new_password: str


class StepUpIn(Schema):
    password: str
    totp_code: str | None = None
