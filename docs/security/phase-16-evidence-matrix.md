# Phase 16 Evidence Matrix — Five-Chain Reliability & Testnet Qualification

Base: `main` at `44eb0cd` (Phase 15 merge, PR #32). Maturity:
Planned / Implemented / Tested / Security Reviewed / Production
Approved. Nothing here is Security Reviewed or Production
Approved. Production signing remains disabled; synthetic/testnet
only; no mainnet or real funds.

## Implemented + tested locally (offline doubles)

| Area | Status | Evidence |
|---|---|---|
| Authorized sign-site consumption (all 4 families / 5 chains) | Implemented + Tested | `mpcsigner/authorized.py`: prepared-transfer facts built inside each pipeline between build and sign; persisted bound intent + opaque bundle consumed via dispatch, or synchronous `authorize` callback receiving prepared facts (sweeps/gas threaded through). Intent verified against network, asset identity (`network:identity`, never ticker), source, destination, amount, fee bound, nonce/sequence, both payload hashes, expiry. Tamper cases refused pre-sign; signer without authorized method never downgraded to blind signing. Phase 16 tests: 13 passed |
| Fee bounds | Implemented + Tested | EVM `gas_limit × max_fee_per_gas`; TRON `fee_limit_sun`; Solana base fee + priority at explicit 200k compute-unit limit (new SetComputeUnitLimit instruction) + destination ATA rent when absent (account probe); TON gross jetton attach / native reserve (weaker bound, A11 below). Bound above intent ceiling refused pre-sign |
| Adapter contract | Implemented + Tested | `waas/chains/base/contract.py`: per-chain capability, fee-bound kind, finality, unsupported list; broadcast error taxonomy (ambiguous vs rejected) |
| Launch gate | Implemented + Tested | Mainnet dispatch refused unless asset withdrawal-enabled + asset/network active (sandbox projects exempt for doubles); seeded mainnet assets remain disabled/planned |
| Solana fail-closed | Implemented + Tested | Non-classic token-program assets refused until explicitly supported |
| TON expiry alignment | Implemented | `valid_until` reduced 3600s → 900s to fit intent max lifetime |
| Sweep claim | Implemented + Tested | Compare-and-swap status transitions (`created→resolving`, `resolved→signing`); losing worker returns refreshed row |
| Gas cap race | Implemented + Tested | Station row lock around cap check + attempt recording; retries count as attempts on the day made (`attempts`/`last_attempt_at`, migration gasstation 0002) |
| Testnet harness | Implemented, not run live | `tests/blockchain_testnets/testnet_qualification.py`: env-gated, secret-free, machine-readable evidence record; reports `blocked` with exact missing prerequisites by default |

## Live testnet evidence actually obtained (read-only probes, 2026-12-06)

Public RPC read-only probes only; no accounts created, no
faucets requested, no credentials invented, nothing broadcast.

| Chain | Probe result |
|---|---|
| BSC testnet | `eth_chainId` = `0x61` (97) |
| Solana devnet | genesis hash returned (devnet identity) |
| TRON Nile | `getnowblock` returned a current block (height ~73.3M) |
| TON testnet | masterchain info returned (seqno ~102.7M) |
| Ethereum Sepolia | Blocked: public endpoints timed out / 403 from this cell |

## Blocked / not run — Phase 16 exit NOT met

Funded testnet qualification (deposit → confirmation → ledger
credit → withdrawal → approval → threshold signing → broadcast
→ settlement → sweep, native + registered token, incl. gas
funding, invalid asset/address, provider outage, duplicates,
ambiguous broadcast) did **not** run on any chain. Exact
prerequisites, none provided: funded testnet wallets, faucet
funds, registered verified testnet token identities (seed has
mainnet USDT only; testnet tokens must not be invented), RPC
credentials/endpoints per chain, running signer cluster with
approval-authority keys, signer gate opened for the run.
Mock/differential results above are not live verification.

## A11 (TON) — partially addressed, still open

Addressed: intent-aligned expiry, gross-attach fee bound.
Still open/prohibited: Wallet V5 (V4R2 only, no migration path),
downstream jetton/native bounce settlement, storage-fee drift
accounting, masterchain-reference finality gating. TON remains
not launch-approved.

## Other open items

- Chain pipelines still hold DB transactions across parts of
  build/sign/broadcast (operations layer does not); full
  prepare/sign transaction splitting remains open.
- EVM stuck-tx replacement, finalised-checkpoint gating, BSC
  legacy fee mode; TRON solidified-block gating and
  energy/bandwidth estimation; Solana durable nonce, v0 loaded
  addresses; fee ledger posting of actual network fees.
- Independent cryptographic/security review uncommissioned;
  Phase 13 workflow file still owner-paste pending, so GitHub
  CI evidence for this phase is unrun at commit time.
- Dashboard untouched/unrun this phase.

## Verification recorded

- Backend SQLite: **290 passed / 7 skipped** (297 collected).
- Backend PostgreSQL 16.2 (local pgserver): **297 passed /
  0 skipped**.
- Ruff clean on touched paths; migrations check clean
  (gasstation 0002 added).
