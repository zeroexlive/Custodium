# Phase 13 Evidence Matrix — Reproducible Verification & Baseline Security

Baseline: `main` at `12a5a87` (audited revision). Draft PR #29
(docs-only CI-evidence refresh) was reconciled, not overwritten:
its claims are superseded by the measured runs recorded in
`AGENTS.md` for this phase. Maturity taxonomy: Planned /
Implemented / Tested / Security Reviewed / Production Approved.
Nothing in this phase is Security Reviewed or Production Approved;
production signing remains disabled.

Counts at baseline (measured, not estimated): 531 tracked files;
backend 312, dashboard 61, Rust MPC 35, docs ~90. Backend tests:
232 collected (231 passed / 1 skipped on SQLite). Dashboard: 28
tests in 5 files. Rust: 20 tests in 4 of 10 crates. API routes: 101.
Top-level `tests/` category directories (blockchain_testnets,
chaos, contract, end_to_end, performance, security) contain only
`.gitkeep` placeholders.

## Prior-audit findings traceability (A01–A13)

| ID | Class | Phase | Status after Phase 13 | Evidence / acceptance |
|---|---|---|---|---|
| A01 signer authorization | Observed (static) | 14 | Open — untouched | Independent canonical-intent authorization + reviewer signoff |
| A02 peer transport trust | Observed (static) | 14 | Open — untouched | Authenticated encrypted per-node identity; multi-host rehearsal |
| A03 withdrawal-limit concurrency | Suspected | 15 | Open — not reproduced in Phase 13 | PostgreSQL concurrent regression in Phase 15 |
| A04 password-reset delivery | **Observed** (regression test: reset request sent no email) | 13 | **Fixed + Tested** | Real email delivery, atomic one-time consume, generic response, throttling, session revocation; invitation/activation replaces emailed temporary passwords |
| A05 SQLite-only CI | **Observed** (testing settings hardcoded SQLite; PG run exposed 5 provisioning failures) | 13 | **Fixed + Tested locally; CI definition updated** | Testing settings honour `DATABASE_URL`; CI matrix SQLite+PostgreSQL; derivation-path length defect fixed with migration |
| A06 fixed quorum selection | Observed (static) | 14 | Open — untouched | Health-aware failover + failure tests |
| A07 resource/session bounds | Observed (static) | 14 | Open — untouched (API body/rate limits added in Phase 13 are a different surface) | Bounded queues/registry in signer service |
| A08 idempotency intent conflict | Observed (static) | 15 | Open — untouched | Canonical intent comparison + concurrent replay tests |
| A09 provisioning conflict errors | Suspected | 14 | Open — PG length defect fixed, typed-error work remains | Typed errors, per-key concurrency, partial-DKG recovery |
| A10 production config defaults | **Observed** (negative-config tests accepted SQLite/wildcard/invalid keys) | 13 | **Fixed + Tested** | Production settings reject SQLite, wildcard/empty hosts, weak/placeholder secrets, invalid Fernet key, console email, non-HTTPS dashboard/signer URLs, missing Redis |
| A11 TON limitations | Observed (documented) | 16 | Open — untouched | Resolve or prohibit; live evidence |
| A12 dependency scans/SBOM | Observed (SBOMs dated 2026-11-12/13; Rust SBOM predates signer_service) | 13 | **Partially fixed** | pip-audit clean locally + in CI; npm audit in CI (blocked by local registry policy); gitleaks + CycloneDX SBOM generation in CI; committed SBOM snapshots still stale — regenerate on release |
| A13 test-category gaps | Observed (empty dirs) | 16–18 | Open — untouched | Real testnet/chaos/perf/E2E suites in later phases |

## Phase 13 requirements

| Requirement | Implementation | Tests | Maturity |
|---|---|---|---|
| Locked installs (uv/npm/Cargo) | `uv sync --locked`, `npm ci` (no fallback), `cargo --locked`, pinned Rust toolchain file | CI definition; local locked runs | Tested (local) |
| SQLite + PostgreSQL matrix | Testing settings honour `DATABASE_URL`; CI postgres service | Full suite both vendors (see AGENTS.md) | Tested (local) |
| Clean + upgrade migrations | New migrations identity 0003, wallets 0003, api_credentials 0003; `makemigrations --check` in CI | Clean migrate in CI; upgrade path = applying 0003s to baseline schema locally | Tested (local) |
| DB trigger invariants | Existing ledger/sweep triggers (unchanged) | Existing suite on PostgreSQL | Tested |
| Concurrent transactions | Atomic token consume (conditional UPDATE), recovery-code row lock | Single-use regression tests; true multi-connection concurrency tests remain Phase 15 (A03) | Implemented/Tested (unit level) |
| Production deploy checks | `check --deploy` CI job with synthetic env | Negative-config subprocess tests (13 cases) | Tested |
| SBOM / dependency / secret scans | CI: pip-audit, npm audit, gitleaks, CycloneDX SBOM artifact | pip-audit clean locally; npm audit blocked locally by registry policy; secret-pattern grep clean | Implemented; CI run pending push |
| Least-privilege CI | `permissions: contents: read`, concurrency cancel, no signer credentials | YAML validated locally | Implemented |
| Password reset delivery | Email with single-use link, generic response, throttle, revoke sessions | `test_phase13_identity.py` | Tested |
| Invitation/activation | Unusable password until activation; resend endpoint; dashboard /activate | Backend + dashboard client tests | Tested |
| Password change | Current-password proof, other sessions revoked; Security view | Backend test | Tested |
| MFA for sensitive roles | Staff/superuser restricted to enrolment until TOTP enabled | Backend test | Tested |
| Recovery codes single-use | Row-locked consumption | Backend test | Tested |
| Step-up | Password+TOTP, 10-min window, required for account disable/enable; Security view | Backend test | Tested |
| Session inventory/revocation | List/revoke own sessions; Security view | Backend test incl. cross-user 404 | Tested |
| Account disable/enable | Admin + step-up, revokes sessions, self-disable refused, audited; Customers view | Backend test | Tested |
| API scope/ownership | Existing tenant checks + cross-tenant rotate/revoke/session tests | `test_phase13_api_config.py`, tenant-isolation suite | Tested |
| Consistent errors + correlation IDs | Middleware + Ninja handlers, `X-Request-ID` echo | Backend test | Tested |
| Body/rate limits | 1 MiB body cap (413), per-IP API limit, credential throttles | Backend tests | Tested |
| HMAC nonce replay | DB-unique nonce (existing), length bounds, prune command + index | Existing HMAC suite | Tested |
| Proxy-aware IP allowlists | Trusted-proxy CIDRs only; allowlist accepts CIDR | Unit + API-key tests | Tested |
| Key expiry/rotation/revocation | Rotation preserves allowlist/expiry; past expiry/empty scopes/invalid IPs rejected | Backend tests | Tested |
| No secrets in logs | Redacting log filter | Unit test | Tested |
| Access matrix | `docs/security/access-matrix.md` | Route inventory (101 routes) | Implemented |

## Open after Phase 13 (honest list)

- CI has not run on GitHub for this phase (workflow file may need
  owner handling; see AGENTS.md). Local evidence only.
- npm audit and cargo audit not executed locally (registry policy /
  tooling); both are wired or tracked for CI.
- Committed SBOM snapshots under `docs/security/sbom/` are stale;
  CI now generates a fresh CycloneDX SBOM as an artifact.
- WebAuthn, SSO/SCIM: not implemented (Phase 17 design).
- Step-up enforced on account disable/enable only; broader rollout
  (API-key management, sweep destinations, platform halt) is Phase
  14/15 policy work.
- A01/A02/A06/A07 (Phase 14), A03/A08 (Phase 15), A11 (Phase 16),
  A13 (Phases 16–18) remain open by design.
