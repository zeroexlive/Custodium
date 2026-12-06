from .base import *  # noqa: F401,F403
from .base import env

DEBUG = True
ALLOWED_HOSTS = ["*"]
# Local-only fallback, never used by production settings.
SECRET_KEY = env("DJANGO_SECRET_KEY", "dev-only-insecure-secret-key-change-me")
# Email verification/reset tokens are returned in API responses ONLY in
# development, so the flows can be exercised without a mail server.
EXPOSE_TOKEN_IN_RESPONSE = True
EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
