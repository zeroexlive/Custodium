"""Base settings for Custodium backend. Environment-specific modules import from here."""
from __future__ import annotations

import os
import urllib.parse
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent.parent


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


# No secret fallback in base settings: development/testing set an
# explicit local-only key, production requires a real one (Phase 13).
SECRET_KEY = env("DJANGO_SECRET_KEY")
DEBUG = False
ALLOWED_HOSTS: list[str] = [
    h.strip() for h in env("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h.strip()
]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "ninja",
    "waas.modules.identity",
    "waas.modules.organizations",
    "waas.modules.projects",
    "waas.modules.api_credentials",
    "waas.modules.networks",
    "waas.modules.assets",
    "waas.modules.audit",
    "waas.modules.wallets",
    "waas.modules.ledger",
    "waas.modules.blacklist",
    "waas.modules.addressbook",
    "waas.modules.evm",
    "waas.modules.indexing",
    "waas.modules.tron",
    "waas.modules.solana",
    "waas.modules.ton",
    "waas.modules.bitcoin",
    "waas.modules.operations",
    "waas.modules.sweeps",
    "waas.modules.webhooks",
    "waas.modules.plans",
    "waas.modules.gasstation",
    "waas.modules.mpcsigner",
]

MIDDLEWARE = [
    "waas.common.middleware.CorrelationIdMiddleware",
    "waas.common.middleware.ApiGuardMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {"context_processors": [
            "django.template.context_processors.request",
            "django.contrib.auth.context_processors.auth",
            "django.contrib.messages.context_processors.messages",
        ]},
    },
]

# --- Database: SQLite by default for local dev; PostgreSQL via DATABASE_URL ---
_database_url = env("DATABASE_URL")
if _database_url.startswith("postgres"):
    _p = urllib.parse.urlparse(_database_url)
    _q = urllib.parse.parse_qs(_p.query)
    DATABASES = {"default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": _p.path.lstrip("/"),
        "USER": urllib.parse.unquote(_p.username or ""),
        "PASSWORD": urllib.parse.unquote(_p.password or ""),
        "HOST": (_q.get("host") or [_p.hostname or "localhost"])[0],
        "PORT": str(_p.port or 5432),
        "OPTIONS": ({"sslmode": _q["sslmode"][0]} if "sslmode" in _q else {}),
    }}
else:
    DATABASES = {"default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": env("SQLITE_PATH", str(BASE_DIR / "db.sqlite3")),
    }}

AUTH_USER_MODEL = "identity.User"
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 10}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True
STATIC_URL = "static/"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# --- Custodium specific ---
# Dedicated key for encrypting recoverable API secrets (Fernet). In production
# this MUST come from a KMS/Vault-managed secret; see waas/security/secret_management.
WAAS_SECRET_ENCRYPTION_KEY = env("WAAS_SECRET_ENCRYPTION_KEY")
# Dashboard bearer tokens (Phase 1). Cookie-based dashboard sessions are the
# documented production direction (docs/api/authentication.md); bearer tokens
# are hashed at rest, revocable and expire.
DASHBOARD_TOKEN_TTL_HOURS = int(env("DASHBOARD_TOKEN_TTL_HOURS", "12"))
EMAIL_VERIFICATION_TTL_HOURS = int(env("EMAIL_VERIFICATION_TTL_HOURS", "24"))
HMAC_TIMESTAMP_WINDOW_SECONDS = 300
REDIS_URL = env("REDIS_URL", "redis://localhost:6379/0")

# MPC signer service (Rust, services/mpc/crates/signer_service).
# The dispatch factories use the remote signer ONLY when the
# operator has explicitly enabled it AND configured a URL — both,
# so neither a stray URL nor a stray flag can activate signing.
# Default state (and the state until the independent cryptographic
# review passes): disabled, fail-closed signers.
MPC_SIGNER_ENABLED = env_bool("MPC_SIGNER_ENABLED", False)
# Prometheus-style /metrics is disabled unless a token is configured
# (Phase 17); the token is a deployment secret, never a tenant credential.
METRICS_TOKEN = env("METRICS_TOKEN", "")
MPC_SIGNER_URL = env("MPC_SIGNER_URL", "")
MPC_SIGNER_TOKEN = env("MPC_SIGNER_TOKEN", "")
# Threshold for newly provisioned wallet keys (t-of-n across the
# signer nodes; the platform default is 2-of-3).
MPC_SIGNER_THRESHOLD = int(env("MPC_SIGNER_THRESHOLD", "2"))

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"json-ish": {"format": "%(asctime)s %(levelname)s %(name)s %(message)s"}},
    "filters": {"redact": {"()": "waas.common.logging_filters.RedactingFilter"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "json-ish",
                             "filters": ["redact"]}},
    "root": {"handlers": ["console"], "level": env("LOG_LEVEL", "INFO")},
}

# --- Phase 13 baseline security ---
EXPOSE_TOKEN_IN_RESPONSE = False
EMAIL_BACKEND = env("EMAIL_BACKEND", "django.core.mail.backends.smtp.EmailBackend")
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", "")
DASHBOARD_BASE_URL = env("DASHBOARD_BASE_URL", "http://localhost:5173")
# Only these proxy CIDRs may supply X-Forwarded-For / X-Forwarded-Proto.
TRUSTED_PROXY_CIDRS: list[str] = [
    c.strip() for c in env("TRUSTED_PROXY_CIDRS").split(",") if c.strip()
]
API_MAX_BODY_BYTES = int(env("API_MAX_BODY_BYTES", str(1024 * 1024)))
API_RATE_LIMIT_PER_MINUTE = int(env("API_RATE_LIMIT_PER_MINUTE", "600"))
DATA_UPLOAD_MAX_MEMORY_SIZE = API_MAX_BODY_BYTES
# Credential-endpoint throttles (per identifier+IP fixed windows).
LOGIN_THROTTLE_LIMIT = int(env("LOGIN_THROTTLE_LIMIT", "10"))
LOGIN_THROTTLE_WINDOW_SECONDS = int(env("LOGIN_THROTTLE_WINDOW_SECONDS", "300"))
PASSWORD_RESET_THROTTLE_LIMIT = int(env("PASSWORD_RESET_THROTTLE_LIMIT", "5"))
PASSWORD_RESET_THROTTLE_WINDOW_SECONDS = int(env("PASSWORD_RESET_THROTTLE_WINDOW_SECONDS", "3600"))
TOTP_THROTTLE_LIMIT = int(env("TOTP_THROTTLE_LIMIT", "10"))
TOTP_THROTTLE_WINDOW_SECONDS = int(env("TOTP_THROTTLE_WINDOW_SECONDS", "300"))
# Staff/superuser accounts must enrol TOTP before using the API
# beyond /me and the 2FA enrolment endpoints.
MFA_REQUIRED_FOR_STAFF = env_bool("MFA_REQUIRED_FOR_STAFF", True)
STEP_UP_MAX_AGE_SECONDS = int(env("STEP_UP_MAX_AGE_SECONDS", "600"))
ACTIVATION_TOKEN_TTL_HOURS = int(env("ACTIVATION_TOKEN_TTL_HOURS", "72"))
PASSWORD_RESET_TOKEN_TTL_HOURS = int(env("PASSWORD_RESET_TOKEN_TTL_HOURS", "2"))
# Cache backs throttling; production requires Redis (cross-instance).
CACHES = {"default": {
    "BACKEND": "django.core.cache.backends.redis.RedisCache",
    "LOCATION": REDIS_URL,
}} if env("CACHE_BACKEND") == "redis" else {"default": {
    "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
}}

# TRON node endpoints per network slug (TronGrid-style HTTP API).
TRON_API_ENDPOINTS: dict[str, list[str]] = {}
TRON_API_KEY = ""

# Solana RPC endpoints per network slug.
SOLANA_RPC_ENDPOINTS: dict[str, list[str]] = {}

# TON (toncenter) endpoints per network slug + optional API key.
TON_API_ENDPOINTS: dict[str, list[str]] = {}
TON_API_KEY = ""
