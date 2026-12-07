"""Canonical bound signing intent (Phase 14, finding A01).

Django constructs and forwards intents, but it does not hold
approval-authority keys and cannot approve its own requests:
approval signatures come from the independent approval domain
(Phase 15 policy workflow) and every signer node verifies them
against its own configured trust roots before participating.
The canonical byte construction mirrors
`services/mpc/crates/signer_service/src/authorization.rs`
exactly (domain prefix + sorted-key compact JSON).
"""
from __future__ import annotations

import hashlib
import json
import time
import uuid

KNOWN_NETWORKS = {
    "ethereum",
    "ethereum-sepolia",
    "bsc",
    "bsc-testnet",
    "tron",
    "tron-nile",
    "solana",
    "solana-devnet",
    "ton",
    "ton-testnet",
    "bitcoin",
    "bitcoin-testnet",
    "bitcoin-signet",
    "bitcoin-regtest",
}
OPERATIONS = {"withdrawal", "sweep", "gas_topup", "consolidation"}
MAX_INTENT_LIFETIME_SECONDS = 900


def _integer_amount(value: str, *, allow_zero: bool) -> bool:
    return (
        isinstance(value, str)
        and value.isdigit()
        and len(value) <= 78
        and (value == "0" or not value.startswith("0"))
        and (allow_zero or value != "0")
    )


def build_intent(
    *,
    operation_id: str,
    tenant_id: str,
    project_id: str,
    wallet_id: str,
    key_id: str,
    network: str,
    asset_id: str,
    operation: str,
    source_address: str,
    destination_address: str,
    amount: str,
    fee_asset_id: str,
    fee_max_amount: str,
    payload_hash: str,
    signing_payload_hash: str,
    policy_version: str,
    nonce_or_sequence: str,
    intent_id: str | None = None,
    issued_at: int | None = None,
    lifetime_seconds: int = 300,
) -> dict:
    """Build and validate a version-1 bound intent dict."""
    if network not in KNOWN_NETWORKS:
        raise ValueError(f"unknown network {network}")
    if operation not in OPERATIONS:
        raise ValueError(f"unknown operation {operation}")
    for field, value in (("asset_id", asset_id), ("fee_asset_id", fee_asset_id)):
        net, sep, identity = value.partition(":")
        if not sep or net != network or not identity:
            raise ValueError(f"{field} must be network:identity for {network}")
    if not _integer_amount(amount, allow_zero=False):
        raise ValueError("amount must be a positive integer string")
    if not _integer_amount(fee_max_amount, allow_zero=True):
        raise ValueError("fee_max_amount must be an integer string")
    for field, value in (
        ("payload_hash", payload_hash),
        ("signing_payload_hash", signing_payload_hash),
    ):
        if len(value) != 64 or any(c not in "0123456789abcdefABCDEF" for c in value):
            raise ValueError(f"{field} must be 64 hex chars")
    if not (0 < lifetime_seconds <= MAX_INTENT_LIFETIME_SECONDS):
        raise ValueError("intent lifetime exceeds the maximum")
    issued = int(time.time()) if issued_at is None else int(issued_at)
    intent = {
        "version": 1,
        "intent_id": intent_id or str(uuid.uuid4()),
        "operation_id": operation_id,
        "tenant_id": tenant_id,
        "project_id": project_id,
        "wallet_id": wallet_id,
        "key_id": key_id,
        "network": network,
        "asset_id": asset_id,
        "operation": operation,
        "source_address": source_address,
        "destination_address": destination_address,
        "amount": amount,
        "fee_asset_id": fee_asset_id,
        "fee_max_amount": fee_max_amount,
        "payload_hash": payload_hash.lower(),
        "signing_payload_hash": signing_payload_hash.lower(),
        "policy_version": policy_version,
        "nonce_or_sequence": nonce_or_sequence,
        "issued_at": issued,
        "expires_at": issued + lifetime_seconds,
    }
    for field in (
        "operation_id",
        "tenant_id",
        "project_id",
        "wallet_id",
        "key_id",
        "source_address",
        "destination_address",
        "policy_version",
        "nonce_or_sequence",
    ):
        if not intent[field] or len(intent[field]) > 256:
            raise ValueError(f"intent {field} is empty or too long")
    return intent


def canonical_bytes(intent: dict) -> bytes:
    """Domain-separated sorted-key compact JSON, byte-identical
    to the Rust signer construction."""
    text = json.dumps(intent, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return b"custodium-intent-v1\0" + text.encode()


def intent_hash(intent: dict) -> str:
    return hashlib.sha256(canonical_bytes(intent)).hexdigest()
