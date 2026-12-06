"""Cross-cutting API middleware: correlation IDs, body-size and
rate limits. Installed first so every response — including errors
raised downstream — carries X-Request-ID.
"""
from __future__ import annotations

import re
import uuid
from collections.abc import Callable
from typing import Any

from django.conf import settings
from django.http import JsonResponse

from waas.common.client_ip import client_ip
from waas.common.throttling import hit

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


class CorrelationIdMiddleware:
    def __init__(self, get_response: Callable) -> None:
        self.get_response = get_response

    def __call__(self, request: Any):
        incoming = request.headers.get("X-Request-ID", "")
        request.correlation_id = (
            incoming if _REQUEST_ID_RE.match(incoming) else uuid.uuid4().hex
        )
        response = self.get_response(request)
        response.headers["X-Request-ID"] = request.correlation_id
        return response


class ApiGuardMiddleware:
    """Reject oversized API bodies and apply a coarse per-IP rate
    limit. Credential endpoints have stricter per-identifier limits
    in the identity router."""

    def __init__(self, get_response: Callable) -> None:
        self.get_response = get_response

    def __call__(self, request: Any):
        if request.path.startswith("/api/"):
            max_body = int(getattr(settings, "API_MAX_BODY_BYTES", 1024 * 1024))
            length = request.META.get("CONTENT_LENGTH")
            try:
                if length and int(length) > max_body:
                    return self._error(request, 413, "Request body too large")
            except (TypeError, ValueError):
                return self._error(request, 400, "Invalid Content-Length")
            limit = int(getattr(settings, "API_RATE_LIMIT_PER_MINUTE", 600))
            if limit > 0 and hit("api-ip", client_ip(request) or "unknown",
                                 limit=limit, window_seconds=60):
                return self._error(request, 429, "Too many requests")
        return self.get_response(request)

    @staticmethod
    def _error(request: Any, status: int, detail: str) -> JsonResponse:
        response = JsonResponse(
            {"detail": detail, "correlation_id": getattr(request, "correlation_id", None)},
            status=status,
        )
        if getattr(request, "correlation_id", None):
            response.headers["X-Request-ID"] = request.correlation_id
        return response
