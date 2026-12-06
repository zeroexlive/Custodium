# Phase 18 Evidence Matrix — Release Governance (Five-Chain Core)

Base: `main` at `efca742` (Phase 17 merge, PR #34). Maturity:
Planned / Implemented / Tested / Security Reviewed / Production
Approved. **Nothing is Security Reviewed or Production Approved.
Production signing remains OFF. Every chain is BLOCKED** by
`governance/release-gates.json` (evaluator exit 2, zero evidence
records). Phase 18 exit is **not met** and cannot be met in-repo:
independent review, pentest, legal sign-off, production
infrastructure, funded testnet qualification, real key ceremony, and
the named written per-chain launch decision are external/owner
actions. This phase implements the governance machinery only; it
simulates none of those gates.

## Implemented + tested locally

| Area | Status | Evidence |
|---|---|---|
| Release gate registry | Implemented | `governance/release-gates.json`: 12 gates (8 global, 4 per-chain × Ethereum/BSC/TRON/Solana/TON), allowed approver roles, exact evidence required, max evidence age, independence flags. Contains no evidence, grants no approval |
| Gate evaluator | Implemented + Tested | `scripts/release_gates.py`: fail-closed; sealed records (SHA-256 canonical JSON), named approver + allowed role, evidence URI+digest refs, validity window + max age; tamper/expiry/stale/future/self-attestation (independent gates)/wrong-role/unnamed/unknown gate+chain refused; launch decision alone never launches. 9 tests in `test_phase18_release_gates.py` (synthetic fixtures, labelled). Default run: all 5 chains BLOCKED, exit 2 |
| SBOM + provenance | Implemented + Tested | `scripts/generate_sbom.py` (stdlib, deterministic, `--check`): backend 63 components from `uv.lock`, dashboard 340 from `package-lock.json`, MPC 286 from `Cargo.lock` (new `mpc-rust.cdx.json`); `provenance.json` with lockfile SHA-256s + git HEAD. Legacy `rust-cargo-metadata.json` superseded, retained |
| Dependency audit refresh | Partial | pip-audit `--strict`: **no known vulnerabilities** (2026-12-07). npm audit: **blocked** by registry policy in this environment (endpoint refused). cargo audit: **unrun** (no cargo tooling). Gate `dependency-audit-clean` therefore BLOCKED |
| Reproducible build procedure | Implemented (docs+script) | `docs/operations/reproducible-builds.md`; bit-for-bit reproducibility and signed artifacts explicitly not claimed |
| Incident/key-ceremony/rollback runbooks | Implemented (docs) | Existing runbooks retained; rollback + change management + release-notes template in `docs/operations/change-management.md`; synthetic tabletop records (3 scenarios + ceremony walkthrough, gaps listed) in `docs/operations/tabletop-drills.md`, labelled SYNTHETIC, satisfying no gate |
| Vulnerability disclosure | Implemented (docs) | `SECURITY.md`: private reporting, scope, safe harbor, response targets (not SLAs), no bounty promised |
| Review RFP package | Implemented (docs) | `docs/mpc/review/rfp-package.md`: Engagement A (cggmp24 alpha, FROST, Phase 14 authorization/identity, lifecycle/recovery, bounds) + Engagement B pentest; evidence checklist updated (SBOM, matrices, registry). **Not sent; nobody contacted** |
| PR #29 docs debt | Reconciled in-repo | Its CI-evidence claims superseded by Phase 13–18 matrices + gate registry; PR itself untouched |

## A01–A13 final traceability (honest status)

| ID | Status | Remaining acceptance |
|---|---|---|
| A01 signer authorization | Implemented + Tested (Phases 14/16) | Independent reviewer signoff (gate: independent-crypto-review) |
| A02 peer transport trust | Implemented + Tested locally; multi-host/TLS rehearsal open | Real-infrastructure rehearsal + reviewer assessment of termination model |
| A03 withdrawal-limit concurrency | Implemented + Tested on PostgreSQL (Phase 15) | None in-repo; pentest coverage |
| A04 password-reset delivery | Fixed + Tested (Phase 13) | None in-repo |
| A05 SQLite-only CI | Fixed locally; workflow update owner-paste pending | Paste workflow/grant permission; green matrix on release commit (gate: ci-green-protected) |
| A06 fixed quorum selection | Implemented + Tested (Phase 14) | Load/chaos evidence (A13) |
| A07 resource/session bounds | Implemented + Tested unit level (Phase 14) | Adversarial load evidence (A13) |
| A08 idempotency intent conflict | Implemented + Tested (Phase 15) | None in-repo; pentest coverage |
| A09 provisioning conflicts | Implemented + Tested (Phase 14) | Lost-node threshold recovery with real shares (ceremony gate) |
| A10 production config defaults | Fixed + Tested (Phase 13) | Production deployment evidence (infra gate) |
| A11 TON limitations | Partially addressed (Phase 16); V5/bounce/storage/finality open | Resolve or prohibit + live evidence (gates: chain-limitations-closed, funded-testnet-qualification) |
| A12 dependency scans/SBOM | Partial: SBOMs current from lockfiles; pip-audit clean; npm audit blocked here; cargo audit unrun; cggmp24 alpha ADR recorded | npm+cargo audit evidence; reviewer assessment (gates: dependency-audit-clean, independent-crypto-review) |
| A13 test-category gaps | Partial: testnet harness + gate tests exist; chaos/performance/E2E suites and real drills still absent | Funded testnet evidence, browser E2E, load/chaos, real drills (multiple gates) |

## Verification recorded

- Backend SQLite: **308 passed / 7 skipped** (9 new Phase 18 tests).
- Backend PostgreSQL (local pgserver): **315 passed / 0 skipped**.
- Gate evaluator default run: all chains BLOCKED, exit 2.
- SBOM `--check`: match lockfiles. pip-audit strict: clean.
  npm audit blocked (registry policy); cargo audit unrun (no cargo).
- Ruff clean on touched Python; `makemigrations --check`: no changes.
- Dashboard untouched/unrun this phase.

## Explicitly not done / not claimed

Independent cryptographic review, penetration test, legal/compliance
sign-off, production infrastructure/backup/PITR evidence, funded
testnet qualification, key ceremony with real shares, real incident
drill, bounded pilot, named written launch decision — none performed,
simulated, or claimed. Phase 19 (Bitcoin) entry requires explicit
owner approval of the gated UTXO workstream (ADR/threat model first;
no mainnet approval exists). Phase 20 (AML/KYT) remains
approval-gated on ADR/provider/jurisdiction; manual blacklist remains
the baseline.
