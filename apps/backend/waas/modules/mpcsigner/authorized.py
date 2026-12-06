"""Authorized signing consumption at chain sign sites (Phase 16).

Chain pipelines build the exact payload first, then resolve an
authorization context (persisted bound intent + opaque approval
bundle, or a synchronous approval callback invoked with the
prepared facts), verify the intent against the built transfer,
and only then call the signer's authorized method. Django holds
no approval keys; signer nodes verify approval signatures.

Fail-closed rules: an authorization that does not match the
built transfer (network, asset identity, source, destination,
amount, fee bound, nonce/sequence, payload hashes, expiry) is
refused before signing, and a signer without an authorized
method is never downgraded to blind signing when an
authorization context is present.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field


class AuthorizationError(RuntimeError):
    """Bound intent does not match the prepared transfer."""


@dataclass(frozen=True)
class PreparedTransfer:
    network: str
    asset_id: str
    fee_asset_id: str
    source_address: str
    destination_address: str
    amount: int
    fee_bound: int
    signing_payload_hash: str
    payload_hash: str
    nonce_or_sequence: str
    destination_aliases: tuple[str, ...] = field(default_factory=tuple)

    def facts(self) -> dict:
        return {
            "network": self.network,
            "asset_id": self.asset_id,
            "fee_asset_id": self.fee_asset_id,
            "source_address": self.source_address,
            "destination_address": self.destination_address,
            "amount": str(self.amount),
            "fee_bound": str(self.fee_bound),
            "signing_payload_hash": self.signing_payload_hash,
            "payload_hash": self.payload_hash,
            "nonce_or_sequence": self.nonce_or_sequence,
        }


@dataclass(frozen=True)
class AuthorizationContext:
    intent: dict
    approvals: list


def asset_identity(asset) -> str:
    identity = asset.contract_or_mint_address or "native"
    return f"{asset.network.slug}:{identity}"


def verify_context(context: AuthorizationContext, prepared: PreparedTransfer) -> None:
    intent = context.intent
    if not isinstance(intent, dict) or not context.approvals:
        raise AuthorizationError("authorization bundle is empty")
    for entry in context.approvals:
        if not isinstance(entry, dict) or not entry.get("authority_id") \
                or not entry.get("signature"):
            raise AuthorizationError("approval bundle entry is malformed")
    checks = {
        "network": prepared.network,
        "asset_id": prepared.asset_id,
        "fee_asset_id": prepared.fee_asset_id,
        "source_address": prepared.source_address,
        "amount": str(prepared.amount),
        "signing_payload_hash": prepared.signing_payload_hash.lower(),
        "payload_hash": prepared.payload_hash.lower(),
        "nonce_or_sequence": prepared.nonce_or_sequence,
    }
    for key, expected in checks.items():
        actual = intent.get(key)
        if isinstance(actual, str):
            actual = actual.lower() if key.endswith("_hash") else actual
        if actual != expected:
            raise AuthorizationError(f"bound intent {key} does not match prepared transfer")
    destinations = {prepared.destination_address, *prepared.destination_aliases}
    if intent.get("destination_address") not in destinations:
        raise AuthorizationError("bound intent destination does not match prepared transfer")
    try:
        fee_max = int(intent.get("fee_max_amount", ""))
    except (TypeError, ValueError) as exc:
        raise AuthorizationError("bound intent fee bound is not an integer") from exc
    if prepared.fee_bound > fee_max:
        raise AuthorizationError(
            f"prepared fee bound {prepared.fee_bound} exceeds intent ceiling {fee_max}"
        )
    expires = intent.get("expires_at")
    if not isinstance(expires, int) or expires <= int(time.time()):
        raise AuthorizationError("bound intent is expired")


def resolve_authorization(authorization, authorize, prepared: PreparedTransfer):
    """Return a verified context or None (no authorization supplied).

    ``authorize`` is a synchronous approval callback receiving the
    prepared facts and returning an AuthorizationContext (or a
    dict with intent/approvals). It runs between build and sign,
    the only point where payload hash, nonce and fee bound exist.
    """
    context = authorization
    if context is None and authorize is not None:
        context = authorize(prepared.facts())
    if context is None:
        return None
    if isinstance(context, dict):
        context = AuthorizationContext(
            intent=context.get("intent") or {},
            approvals=context.get("approvals") or context.get("approval_bundle") or [],
        )
    verify_context(context, prepared)
    return context


def sign_digest(signer, wallet, digest: bytes, prepared: PreparedTransfer,
                authorization=None, authorize=None):
    context = resolve_authorization(authorization, authorize, prepared)
    if context is None:
        return signer.sign_digest(wallet, digest)
    method = getattr(signer, "sign_digest_authorized", None)
    if method is None:
        raise AuthorizationError("signer has no authorized signing method")
    return method(wallet, digest, intent=context.intent, approvals=context.approvals)


def sign_message(signer, wallet, message: bytes, prepared: PreparedTransfer,
                 authorization=None, authorize=None):
    context = resolve_authorization(authorization, authorize, prepared)
    if context is None:
        return signer.sign_message(wallet=wallet, message=message)
    method = getattr(signer, "sign_message_authorized", None)
    if method is None:
        raise AuthorizationError("signer has no authorized signing method")
    return method(wallet, message, intent=context.intent, approvals=context.approvals)
