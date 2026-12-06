"""Typed, dependency-free Custodium API client (stdlib only)."""
from __future__ import annotations

import hashlib
import hmac
import json
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable
from typing import Any

# Transport: (method, url, headers, body_bytes, timeout) -> (status, headers, body_bytes)
Transport = Callable[[str, str, dict[str, str], bytes, float], tuple[int, dict[str, str], bytes]]


class ApiError(Exception):
    """Base API error; carries status, detail and correlation id."""

    def __init__(self, status: int, detail: Any, correlation_id: str | None = None):
        super().__init__(f"Custodium API error {status}: {detail}")
        self.status = status
        self.detail = detail
        self.correlation_id = correlation_id


class AuthenticationError(ApiError):
    pass


class NotFoundError(ApiError):
    pass


class ConflictError(ApiError):
    pass


class ValidationError(ApiError):
    pass


class RateLimitError(ApiError):
    pass


class ServerError(ApiError):
    pass


_ERRORS = {
    401: AuthenticationError,
    403: AuthenticationError,
    404: NotFoundError,
    409: ConflictError,
    422: ValidationError,
    429: RateLimitError,
}


def sign_request(
    secret: str, method: str, path_with_query: str, timestamp: str,
    nonce: str, body: bytes,
) -> str:
    """HMAC-SHA256 over the canonical string (test-vector verified)."""
    canonical = "\n".join(
        [method.upper(), path_with_query, timestamp, nonce,
         hashlib.sha256(body).hexdigest()]
    )
    return hmac.new(secret.encode(), canonical.encode(), hashlib.sha256).hexdigest()


def verify_webhook(
    secret: str, signature_header: str, raw_body: bytes,
    *, tolerance_seconds: int = 300, now: int | None = None,
) -> bool:
    """Verify ``WaaS-Signature: t=<unix>,v1=<hex>`` over raw bytes."""
    parts = dict(
        piece.split("=", 1) for piece in signature_header.split(",") if "=" in piece
    )
    timestamp = parts.get("t", "")
    supplied = parts.get("v1", "")
    if not timestamp.isdigit() or not supplied:
        return False
    current = int(time.time()) if now is None else now
    if abs(current - int(timestamp)) > tolerance_seconds:
        return False
    expected = hmac.new(
        secret.encode(), f"{timestamp}.".encode() + raw_body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, supplied)


def _urllib_transport(
    method: str, url: str, headers: dict[str, str], body: bytes, timeout: float
) -> tuple[int, dict[str, str], bytes]:
    request = urllib.request.Request(
        url, data=body if method != "GET" else None, method=method, headers=headers
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers or {}), exc.read()


class CustodiumClient:
    """Machine-key client. ``base_url`` includes ``/api/v1``.

    Retries: only idempotent requests (GET, or mutations carrying an
    idempotency key) are retried, on 429/5xx/transport errors, with
    exponential backoff. A fresh nonce/timestamp is signed per attempt.
    """

    def __init__(
        self,
        base_url: str,
        api_key_id: str,
        api_secret: str,
        *,
        timeout: float = 30.0,
        max_retries: int = 2,
        transport: Transport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_key_id = api_key_id
        self._secret = api_secret
        self.timeout = timeout
        self.max_retries = max_retries
        self._transport = transport or _urllib_transport
        self._sleep = sleep

    # ------------------------------------------------------------ core
    def request(
        self,
        method: str,
        path: str,
        *,
        query: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> Any:
        method = method.upper()
        path_with_query = path
        if query:
            path_with_query += "?" + urllib.parse.urlencode(
                {k: v for k, v in query.items() if v is not None}
            )
        raw = b"" if body is None else json.dumps(body, separators=(",", ":")).encode()
        # The signed path is the full API path (including /api/v1).
        signed_path = urllib.parse.urlparse(self.base_url).path.rstrip("/") + path_with_query
        retryable = method == "GET" or idempotency_key is not None
        attempt = 0
        while True:
            timestamp = str(int(time.time()))
            nonce = uuid.uuid4().hex
            headers = {
                "Accept": "application/json",
                "Content-Type": "application/json",
                "X-Api-Key-Id": self.api_key_id,
                "X-Timestamp": timestamp,
                "X-Nonce": nonce,
                "X-Signature": sign_request(
                    self._secret, method, signed_path, timestamp, nonce, raw
                ),
            }
            if idempotency_key:
                headers["Idempotency-Key"] = idempotency_key
            try:
                status, resp_headers, resp_body = self._transport(
                    method, self.base_url + path_with_query, headers, raw, self.timeout
                )
            except OSError as exc:
                if retryable and attempt < self.max_retries:
                    attempt += 1
                    self._sleep(min(2 ** attempt, 8))
                    continue
                raise ServerError(0, f"transport error: {exc}") from exc
            if 200 <= status < 300:
                return json.loads(resp_body) if resp_body else None
            if retryable and (status == 429 or status >= 500) and attempt < self.max_retries:
                attempt += 1
                self._sleep(min(2 ** attempt, 8))
                continue
            detail: Any = resp_body.decode("utf-8", "replace")
            correlation_id = resp_headers.get("X-Correlation-Id")
            try:
                parsed = json.loads(resp_body)
                detail = parsed.get("detail", parsed)
                correlation_id = parsed.get("correlation_id", correlation_id)
            except (ValueError, AttributeError):
                pass
            error_type = _ERRORS.get(status, ServerError if status >= 500 else ApiError)
            raise error_type(status, detail, correlation_id)

    # -------------------------------------------------------- resources
    def whoami(self) -> dict[str, Any]:
        return self.request("GET", "/machine/whoami")

    def list_networks(self) -> Any:
        return self.request("GET", "/networks")

    def list_assets(self) -> Any:
        return self.request("GET", "/assets")

    def list_wallets(self, **filters: Any) -> Any:
        return self.request("GET", "/wallets", query=filters)

    def create_wallet(
        self, *, label: str, external_customer_id: str = "",
        purpose: str = "general", group_label: str = "",
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        return self.request(
            "POST", "/wallets",
            body={
                "label": label,
                "external_customer_id": external_customer_id,
                "purpose": purpose,
                "group_label": group_label,
            },
            idempotency_key=idempotency_key or uuid.uuid4().hex,
        )

    def get_wallet(self, wallet_id: str) -> dict[str, Any]:
        return self.request("GET", f"/wallets/{urllib.parse.quote(wallet_id, safe='')}")

    def wallet_balances(self, wallet_id: str) -> dict[str, Any]:
        return self.request(
            "GET", f"/wallets/{urllib.parse.quote(wallet_id, safe='')}/balances"
        )

    def create_withdrawal(
        self, *, wallet_id: str, network: str, asset_id: str,
        destination_address: str, amount: str, external_reference: str = "",
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """``amount`` is an integer base-unit string, never a float."""
        if not amount.isdigit() or int(amount) <= 0:
            raise ValueError("amount must be a positive integer string in base units")
        return self.request(
            "POST", "/withdrawals",
            body={
                "wallet_id": wallet_id,
                "network": network,
                "asset_id": asset_id,
                "destination_address": destination_address,
                "amount": amount,
                "external_reference": external_reference,
            },
            idempotency_key=idempotency_key or uuid.uuid4().hex,
        )

    def list_withdrawals(self, *, status: str = "") -> Any:
        return self.request("GET", "/withdrawals", query={"status": status or None})

    def get_withdrawal(self, request_id: str) -> dict[str, Any]:
        return self.request(
            "GET", f"/withdrawals/{urllib.parse.quote(request_id, safe='')}"
        )

    def lookup_transaction(self, *, network: str, tx_hash: str) -> dict[str, Any]:
        return self.request(
            "GET", "/transactions/lookup",
            query={"network": network, "hash": tx_hash},
        )
