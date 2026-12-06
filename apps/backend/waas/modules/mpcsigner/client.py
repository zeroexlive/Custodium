"""Client for the Custodium MPC signer service (Rust,
`services/mpc/crates/signer_service`).

The signer service performs real threshold ceremonies (cggmp24
ECDSA + FROST Ed25519) across its own participant nodes and holds
all key shares in its own encrypted stores. This client is the
ONLY bridge: Django sends key ids, digests and messages, and
receives public keys and signatures. No key material ever crosses
in either direction.

Signing additionally requires a bound intent plus a quorum of
independent approval-authority signatures (Phase 14, A01): the
legacy blind digest/message paths refuse locally, and Django
holds no approval keys — it only forwards an approval bundle
produced by the independent approval domain.

Activation is deliberately hard to do by accident. The dispatch
factories keep returning the fail-closed `UnavailableSigner`s
unless BOTH hold:

* `MPC_SIGNER_ENABLED` is explicitly true, and
* `MPC_SIGNER_URL` points at a signer node (its coordinator API).

Even then, Custodium's recorded status stays "not Security
Reviewed / not Production Approved" until the independent
cryptographic review (docs/mpc/review/) passes — enabling this
gate is an operator decision that the readiness checklist tracks
as a review-gated action, not a code default.
"""

from __future__ import annotations

import base64
import hashlib

import httpx
from django.conf import settings

from waas.modules.evm.signing import SigningUnavailable as EcdsaUnavailable
from waas.modules.solana.signing import SigningUnavailable as Ed25519Unavailable

# Signing a digest/message runs a live multi-party ceremony;
# allow generous but bounded time.
SIGN_TIMEOUT_SECONDS = 300.0
READ_TIMEOUT_SECONDS = 30.0


class SignerServiceError(EcdsaUnavailable):
    """Typed signer-service error (HTTP status + machine code)."""

    def __init__(self, message: str, *, status: int | None = None, code: str = ""):
        super().__init__(message)
        self.status = status
        self.code = code


def _typed_error(resp: httpx.Response, what: str) -> SignerServiceError:
    code = ""
    detail = ""
    try:
        body = resp.json()
        error = body.get("error") if isinstance(body, dict) else None
        if isinstance(error, dict):
            code = str(error.get("code", ""))
            detail = str(error.get("message", ""))
        elif isinstance(error, str):
            detail = error
    except ValueError:
        pass
    message = f"signer service {what} failed: {resp.status_code}"
    if code:
        message += f" {code}"
    if detail:
        message += f": {detail}"
    return SignerServiceError(message, status=resp.status_code, code=code)


def key_id_for(wallet, curve: str) -> str:
    """The signer-service key id for one of a wallet's keys.

    Key ids are per curve — the signer service stores exactly one
    key per key id, and a wallet holds two independent threshold
    keys (ECDSA for EVM/BSC/TRON, Ed25519 for Solana/TON).
    """
    if curve not in ("ecdsa", "ed25519"):
        raise ValueError(f"unknown curve '{curve}'")
    return f"wallet-{wallet.id}-{curve}"


def signer_enabled() -> bool:
    """True only when the operator has explicitly opened the gate."""
    return bool(
        getattr(settings, "MPC_SIGNER_ENABLED", False)
        and getattr(settings, "MPC_SIGNER_URL", "")
    )


class SignerServiceClient:
    """Thin HTTP client for one signer node's coordinator API."""

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {token}"},
            transport=transport,
            # Internal service: never route through environment
            # proxies (trust_env would also make requests depend on
            # ambient proxy variables).
            trust_env=False,
        )

    def get_key(self, key_id: str) -> dict:
        try:
            resp = self._client.get(
                f"/v1/keys/{key_id}", timeout=READ_TIMEOUT_SECONDS
            )
        except httpx.HTTPError as exc:
            raise EcdsaUnavailable(f"signer service unreachable: {exc}") from exc
        if resp.status_code != 200:
            raise _typed_error(resp, "key lookup")
        return resp.json()

    def create_key(
        self, key_id: str, curve: str, t: int, *, async_: bool = False
    ) -> dict:
        """Provision a new threshold key (operator action; runs a
        DKG ceremony across the signer nodes). Idempotent: an
        existing key with identical parameters returns its public
        metadata (200); conflicts raise a typed 409. With
        ``async_`` the ceremony runs as a tracked operation."""
        try:
            resp = self._client.post(
                "/v1/keys",
                params={"async": "true"} if async_ else None,
                json={"key_id": key_id, "curve": curve, "t": t},
                timeout=30.0 if async_ else 1800.0,
            )
        except httpx.HTTPError as exc:
            raise EcdsaUnavailable(f"signer service unreachable: {exc}") from exc
        if resp.status_code not in (200, 201, 202):
            raise _typed_error(resp, "key creation")
        return resp.json()

    def get_operation(self, operation_id: str) -> dict:
        try:
            resp = self._client.get(
                f"/v1/operations/{operation_id}", timeout=READ_TIMEOUT_SECONDS
            )
        except httpx.HTTPError as exc:
            raise EcdsaUnavailable(f"signer service unreachable: {exc}") from exc
        if resp.status_code != 200:
            raise _typed_error(resp, "operation lookup")
        return resp.json()

    def sign_ecdsa(self, key_id: str, digest: bytes) -> tuple[int, int]:
        raise EcdsaUnavailable(
            "blind digest signing is refused: a bound intent and "
            "independent approval quorum are required"
        )

    def sign_ecdsa_authorized(
        self,
        key_id: str,
        digest: bytes,
        *,
        intent: dict,
        approvals: list[dict],
        signers: list[int] | None = None,
    ) -> tuple[int, int]:
        if len(digest) != 32:
            raise EcdsaUnavailable("digest must be 32 bytes")
        if intent.get("key_id") != key_id:
            raise EcdsaUnavailable("intent key_id does not match the signing key")
        if intent.get("signing_payload_hash") != digest.hex():
            raise EcdsaUnavailable("intent does not bind this digest")
        body: dict = {
            "digest_hex": digest.hex(),
            "intent": intent,
            "approvals": approvals,
        }
        if signers is not None:
            body["signers"] = signers
        try:
            resp = self._client.post(
                f"/v1/keys/{key_id}/sign", json=body, timeout=SIGN_TIMEOUT_SECONDS
            )
        except httpx.HTTPError as exc:
            raise EcdsaUnavailable(f"signer service unreachable: {exc}") from exc
        if resp.status_code != 200:
            raise _typed_error(resp, "signing")
        result = resp.json()
        return int(result["r"], 16), int(result["s"], 16)

    def sign_ed25519(self, key_id: str, message: bytes) -> bytes:
        raise Ed25519Unavailable(
            "blind message signing is refused: a bound intent and "
            "independent approval quorum are required"
        )

    def sign_ed25519_authorized(
        self,
        key_id: str,
        message: bytes,
        *,
        intent: dict,
        approvals: list[dict],
        signers: list[int] | None = None,
    ) -> bytes:
        if intent.get("key_id") != key_id:
            raise Ed25519Unavailable("intent key_id does not match the signing key")
        if intent.get("signing_payload_hash") != hashlib.sha256(message).hexdigest():
            raise Ed25519Unavailable("intent does not bind this message")
        body: dict = {
            "message_b64": base64.b64encode(message).decode(),
            "intent": intent,
            "approvals": approvals,
        }
        if signers is not None:
            body["signers"] = signers
        try:
            resp = self._client.post(
                f"/v1/keys/{key_id}/sign", json=body, timeout=SIGN_TIMEOUT_SECONDS
            )
        except httpx.HTTPError as exc:
            raise Ed25519Unavailable(f"signer service unreachable: {exc}") from exc
        if resp.status_code != 200:
            raise _typed_error(resp, "signing")
        return bytes.fromhex(resp.json()["signature"])

def default_client() -> SignerServiceClient:
    return SignerServiceClient(
        settings.MPC_SIGNER_URL,
        getattr(settings, "MPC_SIGNER_TOKEN", ""),
    )


class RemoteEcdsaSigner:
    """`SignerPort` backed by the MPC signer service (ECDSA)."""

    def __init__(self, client: SignerServiceClient) -> None:
        self._client = client

    def wallet_public_key(self, wallet) -> bytes:
        meta = self._client.get_key(key_id_for(wallet, "ecdsa"))
        if meta.get("curve") != "secp256k1":
            raise EcdsaUnavailable("wallet key is not an ECDSA key")
        return bytes.fromhex(meta["public_key"])

    def sign_digest(self, wallet, digest: bytes) -> tuple[int, int]:
        return self._client.sign_ecdsa(key_id_for(wallet, "ecdsa"), digest)

    def sign_digest_authorized(
        self, wallet, digest: bytes, *, intent: dict, approvals: list[dict]
    ) -> tuple[int, int]:
        return self._client.sign_ecdsa_authorized(
            key_id_for(wallet, "ecdsa"), digest, intent=intent, approvals=approvals
        )


class RemoteEd25519Signer:
    """`Ed25519SignerPort` backed by the MPC signer service (FROST)."""

    def __init__(self, client: SignerServiceClient) -> None:
        self._client = client

    def wallet_public_key(self, wallet) -> bytes:
        try:
            meta = self._client.get_key(key_id_for(wallet, "ed25519"))
        except EcdsaUnavailable as exc:
            raise Ed25519Unavailable(str(exc)) from exc
        if meta.get("curve") != "ed25519":
            raise Ed25519Unavailable("wallet key is not an Ed25519 key")
        return bytes.fromhex(meta["public_key"])

    def sign_message(self, wallet, message: bytes) -> bytes:
        return self._client.sign_ed25519(key_id_for(wallet, "ed25519"), message)

    def sign_message_authorized(
        self, wallet, message: bytes, *, intent: dict, approvals: list[dict]
    ) -> bytes:
        return self._client.sign_ed25519_authorized(
            key_id_for(wallet, "ed25519"), message, intent=intent, approvals=approvals
        )
