from .base import *  # noqa: F401,F403
from .base import DATABASES as _BASE_DATABASES

DEBUG = False
SECRET_KEY = "test-only-secret-key-not-for-production-0123456789"
EXPOSE_TOKEN_IN_RESPONSE = True  # tests need verification/reset tokens
# Phase 13: the test suite runs on SQLite by default and on real
# PostgreSQL when DATABASE_URL points at one (CI matrix). Previously
# this module hardcoded SQLite, so CI never exercised PostgreSQL.
if _BASE_DATABASES["default"]["ENGINE"] == "django.db.backends.postgresql":
    DATABASES = _BASE_DATABASES
else:
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
