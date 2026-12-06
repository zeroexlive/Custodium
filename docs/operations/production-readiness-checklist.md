# Production Readiness Checklist — Custodium

The single gate list between the current state and a production
approval decision. Statuses are updated only with evidence; the
approval itself is a separate, named, dated, written decision by
the owner (last row). Current verdict: **NOT Production Approved.**

Updated: 2026-12-07 (Phase 18 release governance; see
`docs/security/phase-18-evidence-matrix.md`). Machine-readable gate
registry: `governance/release-gates.json` + `scripts/release_gates.py`
(all five chains BLOCKED, zero evidence records).

## Engineering verification

| Gate | Status | Evidence |
|---|---|---|
| Full backend suite on SQLite | ✅ Closed | Phase 18: 308 passed / 7 skipped (PostgreSQL-only concurrency and wei-scale cases skipped; see AGENTS.md) |
| Full backend suite on **PostgreSQL** (production vendor), incl. wei-scale ledger test and DB-level append-only triggers | ✅ Closed 2026-12-06 | Phase 18 run against local PostgreSQL (pgserver): **315 passed, 0 skipped** |
| Django production deploy checks | ✅ Closed 2026-11-13 | `manage.py check --deploy` with production settings: **no issues** (HSTS preload added; SECRET_KEY minimum length enforced; proxy SSL header for the nginx topology) |
| Dependency vulnerability scan — Python | ✅ Closed 2026-12-07 | `pip-audit --strict`: no known vulnerabilities (Phase 18 refresh) |
| Dependency vulnerability scan — Rust | ⏳ Tooling | `cargo audit` run pending its build in the dev VM; cggmp21 rejected, cggmp24 alpha risk recorded in ADR 0008; cargo-audit still unrun at Phase 18 (no cargo tooling in environment) |
| Dependency vulnerability scan — npm | ⚠️ Blocked here | The sandbox's registry proxy refuses the npm audit endpoint; run `npm audit` in CI or any normal environment before launch |
| Secret scan (tree + full git history) | ✅ Closed 2026-11-13 | No credentials found (only third-party library fixtures inside the untracked local venv) |
| SBOMs produced | ✅ Closed 2026-12-07 | `scripts/generate_sbom.py` from lockfiles: backend 63, dashboard 340, MPC 286 components + `provenance.json`; `--check` verifies freshness |
| SSRF socket-level DNS pinning (resolver + webhooks) | ✅ Closed 2026-11-13 | `waas/common/http_pinning.py`; validated IP is the connected IP, hostname preserved for Host/SNI/cert; unit + resolver-path tests |
| Solana priority fees | ✅ Closed 2026-11-13 | Median of recent prioritization fees, hard cap 500k micro-lamports/CU, ComputeBudget instruction prepended; graceful zero when the cluster reports none |
| Dashboard typecheck/tests/build + SDK contract tests | ✅ Closed locally 2026-12-07 | Dashboard 33 tests + build; Python SDK 5, TypeScript SDK 5; browser E2E/screenshot unrun (no browser binary in cell) |
| CI green on `main` | ⚠️ Pending Phase 13 push | Workflow rewritten Phase 13 (locked installs, SQLite+PostgreSQL matrix, deploy checks, scans, SBOM); not yet run on GitHub for this phase — confirm in the GitHub UI after push |

## External evidence (owner actions — cannot be produced in-repo)

| Gate | Status | Notes |
|---|---|---|
| Independent threshold-crypto review (Engagement A) | ❌ Open | Package + sendable brief ready: `docs/mpc/review/` incl. `commissioning-brief.md`. **Gates production signing.** |
| Production signer implementation (transport, share storage, ceremony orchestration) + its implementation review | ⚠️ Built, review open | Implementation built 2026-11-13 and Phase 14 authorization/identity/lifecycle added 2026-12-06 (`services/mpc/crates/signer_service`, `docs/architecture/production-signer.md`, `docs/security/phase-14-evidence-matrix.md`), locally tested; the implementation review (Engagement A scope) has not happened, and the Django activation gate stays off until it passes |
| Independent penetration test (Engagement B) | ❌ Open | Brief in the same commissioning document |
| Legal / compliance review | ❌ Open | Custody licensing per operating jurisdiction |
| Funded testnet soaks, all five chains (deposit → credit → withdrawal → sweep, reconciliation clean) | ❌ Open | Requires network egress + faucet funds; never executed from the dev sandbox |
| Live deployment rehearsal (installer + 6-server topology on real hosts), backup/restore + DR drills, key ceremony + share-restore drills | ❌ Open | Procedures written (`docs/operations/`); execution needs infrastructure |
| Temporal wiring (spec deviation) | ⚠️ Accepted deviation for now | ADR 0009: PostgreSQL state machines, leases, and transactional outbox are the Phase 15 durable core; revisit before production approval or scale-out |
| TON Wallet V5, outbound Jetton bounce tracking, storage-fee drift accounting | ⚠️ Known limitations | Recorded in the TON implementation record; reconciliation halts are the compensating control for accounting drift |
| **Production approval decision** (named, dated, written) | ❌ Not granted | Only after every ❌ above closes |
