"""Env-gated live testnet qualification harness (Phase 16, A13).

Skipped by default. This harness never creates accounts,
requests faucets, or invents credentials: Lucas supplies funded
testnet wallets, registered testnet token identities, RPC
endpoints, a running signer cluster and approval-authority keys
via environment, then runs:

    CUSTODIUM_TESTNET_QUALIFICATION=1 \
    CUSTODIUM_TESTNET_EVIDENCE=/path/evidence.json \
    python tests/blockchain_testnets/testnet_qualification.py

Each chain step (deposit, confirmation, ledger credit,
withdrawal, approval, threshold signing, broadcast, settlement,
sweep, plus invalid asset/address, provider outage, duplicate
events, ambiguous broadcast) is recorded pass/fail/blocked in a
machine-readable evidence record. Without the prerequisites the
record says "blocked" per chain — mock or differential results
are never reported as live verification.
"""
from __future__ import annotations

import json
import os
import sys

CHAINS = (
    "ethereum-sepolia", "bsc-testnet", "tron-nile",
    "solana-devnet", "ton-testnet",
)
STEPS = (
    "deposit", "confirmation", "ledger_credit", "withdrawal",
    "approval", "threshold_signing", "broadcast", "settlement",
    "sweep", "invalid_asset_address", "provider_outage",
    "duplicate_events", "ambiguous_broadcast",
)
REQUIRED_ENV = (
    "CUSTODIUM_TESTNET_RPC_URLS",       # JSON map network -> URL
    "CUSTODIUM_TESTNET_FUNDED_WALLETS",  # JSON map network -> wallet id
    "CUSTODIUM_TESTNET_TOKEN_ASSETS",    # JSON map network -> asset id
    "CUSTODIUM_TESTNET_SIGNER_URL",
    "CUSTODIUM_TESTNET_APPROVAL_BUNDLE_CMD",
)


def evidence_record() -> dict:
    missing = [name for name in REQUIRED_ENV if not os.environ.get(name)]
    enabled = os.environ.get("CUSTODIUM_TESTNET_QUALIFICATION") == "1"
    chains = {}
    for chain in CHAINS:
        if not enabled or missing:
            chains[chain] = {
                "status": "blocked",
                "steps": {step: "not_run" for step in STEPS},
                "prerequisites_missing": missing,
            }
        else:
            # Live execution is driven through the backend test
            # suite with the supplied environment; this entrypoint
            # records the gate state honestly until that run exists.
            chains[chain] = {
                "status": "ready_not_run",
                "steps": {step: "not_run" for step in STEPS},
                "prerequisites_missing": [],
            }
    return {"phase": 16, "live": False, "chains": chains}


def main() -> int:
    record = evidence_record()
    out = os.environ.get("CUSTODIUM_TESTNET_EVIDENCE")
    text = json.dumps(record, indent=2, sort_keys=True)
    if out:
        with open(out, "w", encoding="utf-8") as handle:
            handle.write(text + "\n")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
