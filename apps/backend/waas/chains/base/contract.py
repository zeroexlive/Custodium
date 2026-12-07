"""Common chain adapter contract (Phase 16).

The five networks share four pipeline families. This module is
the explicit contract every family satisfies: identity by
network + contract/mint/master (never ticker), integer base
units, prepared-transfer facts for bound-intent verification,
provable fee bounds, and error classification distinguishing
definite rejection from ambiguous broadcast outcomes. Finality
semantics remain per-chain and are never forced identical.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ChainCapability:
    network: str
    family: str
    testnet_network: str
    signature_scheme: str
    fee_bound_kind: str
    finality: str
    unsupported: tuple[str, ...]


CAPABILITIES = (
    ChainCapability(
        "ethereum", "evm", "ethereum-sepolia", "ecdsa_secp256k1",
        "gas_limit*max_fee_per_gas", "confirmations_required count",
        ("finalised-checkpoint gating", "stuck-tx replacement"),
    ),
    ChainCapability(
        "bsc", "evm", "bsc-testnet", "ecdsa_secp256k1",
        "gas_limit*max_fee_per_gas", "confirmations_required count",
        ("legacy gasPrice fee mode", "stuck-tx replacement"),
    ),
    ChainCapability(
        "tron", "tron", "tron-nile", "ecdsa_secp256k1",
        "fee_limit_sun", "confirmations_required count",
        ("solidified-block gating", "energy/bandwidth estimation"),
    ),
    ChainCapability(
        "solana", "solana", "solana-devnet", "ed25519",
        "base+priority_at_cu_limit+ata_rent", "finalized commitment",
        ("token-extensions program", "durable nonce", "v0 loaded addresses"),
    ),
    ChainCapability(
        "bitcoin", "bitcoin", "bitcoin-testnet", "ecdsa_secp256k1",
        "fee_sat_from_vsize*rate (intent ceiling)",
        "confirmations_required count (6)",
        ("taproot/schnorr signing", "mainnet activation",
         "live deposit indexing", "cpfp", "batch payouts"),
    ),
    ChainCapability(
        "ton", "ton", "ton-testnet", "ed25519",
        "gross_attach_or_native_reserve (weaker, A11)",
        "masterchain reference recorded, not gated",
        ("wallet v5", "downstream jetton bounce settlement",
         "storage-fee drift accounting"),
    ),
)

BY_NETWORK = {c.network: c for c in CAPABILITIES}
TESTNET_NETWORKS = tuple(c.testnet_network for c in CAPABILITIES)


def capability_for(network_slug: str) -> ChainCapability:
    for capability in CAPABILITIES:
        if network_slug in (capability.network, capability.testnet_network):
            return capability
    raise ValueError(f"no chain capability contract for {network_slug}")


def classify_broadcast_error(exc: Exception) -> str:
    """Definite rejection vs ambiguous outcome taxonomy."""
    name = type(exc).__name__
    if name in ("ProviderUnavailable", "TimeoutError", "ConnectionError"):
        return "ambiguous"
    if name in ("BroadcastRejected", "TransactionRejected", "RevertError"):
        return "rejected"
    return "unknown"
