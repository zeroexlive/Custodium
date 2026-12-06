"""Custodium Python SDK (Phase 17).

Server-to-server client for the Custodium WaaS API. Authenticates
with the platform HMAC-SHA256 scheme (see
``docs/api/hmac-test-vectors.md``). Amounts are integer base units
passed as strings — never floats. The SDK holds no custody keys
and cannot sign chain transactions; it only calls the API.
"""
from .client import (
    ApiError,
    AuthenticationError,
    ConflictError,
    CustodiumClient,
    NotFoundError,
    RateLimitError,
    ServerError,
    ValidationError,
    sign_request,
    verify_webhook,
)

__version__ = "0.1.0"
__all__ = [
    "ApiError",
    "AuthenticationError",
    "ConflictError",
    "CustodiumClient",
    "NotFoundError",
    "RateLimitError",
    "ServerError",
    "ValidationError",
    "sign_request",
    "verify_webhook",
    "__version__",
]
