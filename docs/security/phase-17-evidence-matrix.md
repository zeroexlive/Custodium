# Phase 17 Evidence Matrix — Enterprise Console, Developer Platform, Operations

Base: `main` at `0770340` (Phase 16 merge, PR #33). Maturity:
Planned / Implemented / Tested / Security Reviewed / Production
Approved. Nothing here is Security Reviewed or Production
Approved. Production signing remains disabled; synthetic data
only; no mainnet, real funds, credentials, or deployment.

## Implemented + tested locally

| Area | Status | Evidence |
|---|---|---|
| Operations console GUI | Implemented + Tested | New dashboard Operations view wired to real APIs: approvals queue (asset identity, amount, destination, policy version + decision trace, fee ceiling, quorum, expiry, bound-intent hash/bundle count; approve/reject), intent-bundle attach, policy rule sets (list/create draft/activate/rollback draft/simulate), scoped halts (list/raise/release), treasury batches (list/create from approved withdrawals/dual-approve), wallet reconciliation, platform halt (staff), journal CSV export. Step-up collected in-memory for sensitive mutations. Dashboard client tests + typecheck + build |
| Console backend endpoints | Implemented + Tested | `GET …/scoped-halts`, `GET …/treasury-batches`, `POST …/treasury-batches/{id}/approve`, `POST …/policy-rule-sets/{id}/rollback`, `GET …/reconciliation` (wallet tenant-scoped; network-wide staff-only). Withdrawal serialization additively exposes policy trace/intent metadata; bundle signatures never exposed |
| Authorization tightening | Implemented + Tested | Network/asset-scoped rule sets and platform/organization/network halts are operator-only; halt release and rule-set activation/rollback verify tenant scope (cross-tenant = 404); wallet halts must reference a wallet in the project; maker-checker retained (creator cannot activate rule set or approve batch) |
| Wallet vault labels | Implemented + Tested | `purpose` (deposit/treasury/payout/reserve/general) + `group_label`, migration wallets 0005, API validation/filters, dashboard create form + list column. Hot/warm/cold classification is **not** claimed — labels are operational only, not technically enforced |
| Python SDK | Implemented + Tested | `packages/sdk/python` (`custodium-sdk` 0.1.0, stdlib only): typed client, HMAC canonical signing (platform test vectors), error taxonomy with correlation ids, idempotent-only retries with backoff, webhook verification, integer-string amounts. Wheel built and installed to a scratch target; 5 contract tests |
| TypeScript SDK | Implemented + Tested | `packages/sdk/typescript` (`@custodium/sdk` 0.1.0, Node ≥ 20, server-side): same signing/vectors/errors/retries/webhook verification; amounts are strings, float amounts refused. Compiled with `tsc` (strict) and 5 node:test contract tests pass |
| OpenAPI contract | Implemented + Tested | `packages/contracts/openapi/openapi.json` generated from the real Ninja API by `scripts/export_openapi.py` (94 paths); Postman collection generated beside it; SDK contract tests assert SDK paths exist in the schema; `docs/api/versioning.md` records compatibility/deprecation policy and changelog |
| Observability | Partially implemented + Tested | `/healthz`, `/readyz` retained; token-gated `/metrics` (404 unless `METRICS_TOKEN` set) with aggregate counts only, no tenant labels. Monitoring doc updated with honest implemented/not-implemented split |
| Backup/restore rehearsal | Tested (synthetic, app-level) | Automated dumpdata → delete → loaddata → verify rehearsal with SHA-256 recorded; DR doc states this is not a PITR/share-restore drill and measures no RPO/RTO |
| Deployment hardening docs | Implemented (docs only) | Six-server doc: metrics token, trust-domain separation, secret sources, additive-migration rollback. No deployment performed |
| Audit/journal CSV GUI | Implemented | Audit view download button; Operations journal export; both call real export endpoints |

## GUI reachability audit

Reachable in the dashboard: overview, organizations, projects,
API keys, security (TOTP/sessions/password), wallets (purpose/
group), addresses/UID lookup, transaction explorer, assets,
sweeps + endpoint + settings, address book, deposit policies,
gas station, blacklist, withdrawals, operations (above),
webhooks (endpoints/deliveries/replay/secret rotation), team,
billing, customers (staff), audit + CSV export.

Backend features without GUI (recorded, not hidden):
consolidation schedules (service/model only, no API yet), outbox
inspection, network-wide reconciliation (staff API; GUI is
wallet-scoped), support lookup (staff API), signer/key-lifecycle
operations (CLI/operator only by design — never dashboard).

## Verification recorded

- Backend SQLite: **299 passed / 7 skipped** (9 new Phase 17 tests).
- Backend PostgreSQL (local pgserver): **306 passed / 0 skipped**.
- Dashboard: typecheck clean, **33 tests passed**, production
  build succeeds (Operations view chunk emitted).
- Python SDK: **5 passed**; wheel built + installed to scratch.
- TypeScript SDK: strict `tsc` build clean, **5 tests passed**
  (compiled with the dashboard's TypeScript; SDK `npm install`
  itself unrun — no registry access assumed).
- Ruff clean on touched paths; `makemigrations --check` clean
  (only the known SQLite ledger warning).

## Explicitly not done / not claimed

- **Screenshot/E2E browser verification unrun**: no Chromium/
  Firefox/Playwright/Puppeteer binary exists in this cell, so the
  Operations view was verified by typecheck, unit/client tests,
  and production build only. No mockup substituted. Phase 17 exit
  (real browser E2E) is therefore **not fully met**.
- SSO (OIDC/SAML) and SCIM: not implemented; design review and
  owner decision required before building.
- Webhook taxonomy remains the 5 emitted event types
  (deposit.credited, withdrawal.completed/failed,
  sweep.completed/failed); the wider Phase 17 taxonomy
  (approval/policy/halt/gas/reconciliation events) is not emitted
  yet and is not advertised as subscribable.
- OpenTelemetry traces, latency histograms, indexer/RPC/signer
  exporters, Alertmanager/Grafana, measured SLOs/benchmarks:
  not implemented; monitoring targets remain unproven.
- PostgreSQL PITR, six-host topology, share-restore and DR drills
  on real infrastructure: unrun (Phase 18 gates).
- Independent cryptographic/security review uncommissioned;
  Phase 13 workflow file still owner-paste pending, so GitHub CI
  evidence for this phase is unrun at commit time.
- i18n: dashboard remains English-only; touched UI uses labelled
  controls, `role=alert/status`, table header scopes, and
  keyboard-reachable native inputs/selects/buttons. No automated
  accessibility audit tool was run.
