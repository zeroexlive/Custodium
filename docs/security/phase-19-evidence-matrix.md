# Phase 19 Evidence Matrix — Bitcoin/UTXO (gated)

Base: `main` at `839a542` (Phase 18 merge, PR #35). Owner
approved starting the workstream and, after an execution-risk
notice, running/testing/editing locally. **No mainnet approval.**
Nothing is Security Reviewed or Production Approved; production
signing OFF; all release gates BLOCKED including bitcoin.

## Implemented + tested locally (synthetic)

| Area | Status | Evidence |
|---|---|---|
| ADR + threat model | Implemented | `docs/adr/0010-bitcoin-utxo.md`: P2WPKH-only initial spend type, no Taproot/HD claims, RBF policy, Core indexing requirement |
| Registry disabled | Implemented + Tested | Seed adds bitcoin/testnet/signet/regtest + BTC (8dp), planned, deposits/withdrawals disabled; dispatch family `bitcoin`; mainnet refused unconditionally, testnet refused while disabled |
| Address validation | Implemented + Tested | BIP-173/BIP-350 published vectors (P2WPKH/P2WSH/P2TR scriptPubKeys exact), Base58Check P2PKH/P2SH, network mismatch + wrong-encoding checksum refused |
| UTXO model + selection | Implemented + Tested | Persistent outpoints, unique per network, reservation status; deterministic selection, confirmed-only, integer sat/vB, dust, duplicate/insufficient refused |
| Unsigned tx + intent binding | Implemented + Tested | Deterministic serialization, strict parse (trailing bytes refused), intent binds inputs hash/outputs/change/fee ceiling; tamper cases refused. No signing code |
| Deposit indexing | Double only | Confirmations/dedup/reorg rollback modelled; no live node, no credit path |
| Release gates | Implemented + Tested | `bitcoin` added to gate registry; evaluator blocks it on all gates (zero evidence) |
| Dashboard | Generic | Assets/wallets views are API-driven; seeded BTC appears disabled/planned. No dashboard code change; browser E2E still unrun (Phase 17 gap) |

## Not run / blocked — Phase 19 exit NOT met

Bitcoin Core regtest cross-check, live testnet/signet funded
qualification, MPC threshold signing of Bitcoin sighashes,
PSBT interop, batch payout/consolidation execution, backup/
restore proof, independent crypto review of the Bitcoin signing
path, chain-specific mainnet approval. Prerequisites: Core node
(regtest/testnet), funded testnet wallets, signer cluster with
approval arrangement, reviewer engagement.

## Verification recorded

- Backend SQLite: **314 passed / 7 skipped** (6 new Phase 19 tests).
- Backend PostgreSQL (local pgserver): **321 passed / 0 skipped**.
- Gate evaluator: all six chains incl. bitcoin BLOCKED, exit 2.
- Ruff clean on touched paths; migrations check clean.
