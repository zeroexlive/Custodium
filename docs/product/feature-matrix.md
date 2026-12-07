# Feature Matrix — Custodium vs. a Usable MPC Wallet Service

Audited 2026-11-13 against the feature surface a tenant needs to
run a real custody integration (the checklist commercial MPC
WaaS products are compared on). Status meanings:

- **Available** — implemented and covered by the backend suite.
- **Gated** — implemented; activation waits on the independent
  cryptographic review (the signer gate). Not a missing feature.
- **Added 2026-11-13** — gaps found by this audit and closed in
  the same pass.
- **Out of scope** — deliberately excluded by the product spec,
  with the reason recorded.
- **External** — not a code feature; an operational/owner action.

## Accounts & access

| Feature | Status | Where |
|---|---|---|
| Customer accounts: **admin-created only** (no public registration — removed 2026-11-14); platform owner / global admins create customers; invitation/activation link emailed, customer sets own password (no temporary password) | **Changed 2026-12-06 (Phase 13)** | `POST/GET /admin/customers` (staff/superuser only); login, password reset, email verification under `/auth/*`; dashboard requires a server-confirmed session on every route |
| Deposit addresses by customer UID (manual dashboard entry or API: UID + chain → address), address↔UID search with status + deposit summary | **Added 2026-11-14** | `POST/GET /deposit-addresses`; wallets (`external_customer_id` = the customer's UID) |
| Organizations, projects (sandbox/production), team roles (owner/administrator/developer/finance_operator/withdrawal_approver/viewer) | Available | organizations, projects |
| **Two-factor auth (TOTP) with recovery codes** | **Added 2026-11-13** | `/auth/2fa/setup|enable|disable|verify`; secret Fernet-encrypted, recovery codes stored as digests, login pauses at a signed 5-minute challenge |
| API keys: create/rotate/revoke, scopes, secret shown once | Available | api_credentials |
| **API-key IP allowlist + expiry, settable at creation** | **Added 2026-11-13** | enforcement already existed in machine auth; `ApiKeyIn` now accepts `ip_allowlist` / `expires_at` |
| HMAC-SHA256 machine auth, nonce replay protection | Available | `waas/api/authentication.py`, `docs/api/hmac-test-vectors.md` |
| Audit log + CSV export, staff support lookup | Available | audit |
| Password reset by email, password change, session inventory/revocation, account disable/enable (step-up), staff MFA enforcement, login/reset/TOTP throttling | **Added 2026-12-06 (Phase 13)** | identity; dashboard Security/Customers views, /reset-password, /activate |
| Reproducible CI: locked installs, SQLite+PostgreSQL matrix, production deploy checks, dependency/secret scans, SBOM generation | **Added 2026-12-06 (Phase 13)** | `.github/workflows/ci.yml`; evidence in `docs/security/phase-13-evidence-matrix.md` |

## Wallets & addresses

| Feature | Status | Where |
|---|---|---|
| Threshold wallets (2-of-3 default, configurable), per-customer via `external_customer_id` | Gated | wallets + mpcsigner |
| Wallet provisioning (real DKG, address derivation, activation) | Gated | `POST /wallets/{id}/provision`, `provision_wallet` command; rehearsal in `docs/operations/provisioning-rehearsal.md` |
| One address per network (10 seeded networks, 5 chains) | Gated (derivation) / Available (registry) | wallets |
| Freeze / archive lifecycle | Available | wallet status API |
| Balances per wallet and per project (integer base units) | Available | ledger |
| Custom token registration (network + contract/mint identity) | Available | `POST /assets` |

## Money movement

| Feature | Status | Where |
|---|---|---|
| Deposit detection, confirmations, reorg reversal, blacklist holds | Available | indexing |
| Transaction lookup by hash (tenant + public projections) | Available | `/transactions/lookup` |
| Withdrawals with policy engine: hard limits, approval quorum, maker-checker | Available | operations |
| Versioned policy rule sets, simulation/decision trace, scoped halts, treasury batches | Implemented + Tested locally (Phase 15 backend; Phase 17 Operations console GUI) | operations policy API + dashboard Operations view; `docs/security/phase-17-evidence-matrix.md` |
| Per-wallet/network/asset reconciliation report | Implemented + Tested locally (Phase 15; Phase 17 console endpoint + GUI) | indexing `wallet_reconciliation_report`; Operations view |
| Authorized sign-site intent consumption + fee bounds (5 chains) | Implemented + Tested locally (Phase 16, offline); funded testnet qualification blocked | `mpcsigner/authorized.py`; `docs/security/phase-16-evidence-matrix.md` |
| **Destination address book + optional withdrawal allowlist enforcement** | **Added 2026-11-13** | `/address-book`, `/address-book/policy`; enforced beside the blacklist check in withdrawal creation |
| Manual blacklist (never an AML/KYT claim) | Available | blacklist |
| Service fee + actual network fee accounting | Available | operations |
| Sweeps via tenant resolver endpoint, immutable snapshots | Available | sweeps (ADR 0006 — no destination in requests, ever) |
| **Static hot-wallet destinations (manual mode, per project + network)** | **Added 2026-11-13** | `SweepPolicy.destination_mode=static`, `/sweep-destinations`, `/sweep-policy`; ADR 0006 amended by the owner — request-side prohibitions unchanged |
| **Deposit minimum per project + asset (held deposits accumulate until they reach it; no maximum by design)** | **Added 2026-11-13** | indexing `DepositPolicy`, `/deposit-policies`; enforced in the shared confirmation pass |
| **Withdrawal minimum (`min_single_amount`, beside the existing max/daily limits)** | **Added 2026-11-13** | operations policy API + creation enforcement |
| **Automatic gas-station setup at project creation (funding wallet + one station per network)** | **Added 2026-11-14** | `setup_project_gas_station` on POST /projects; per-family defaults; addresses appear at wallet provisioning |
| **Create-address API: POST /wallets/{id}/addresses returns or derives the address for a network** | **Added 2026-11-14** | Derives from the wallet's stored group public key (persisted at provisioning; public material only); 409 when unprovisioned; machine scopes addresses:write/wallets:write |
| **Gas-station top-up address surfaced in the API** | **Added 2026-11-13** | `GET /gas-stations` returns `top_up_address` (the funding wallet's address on that network) |
| **Auto-sweep rules (balance-threshold triggers)** | **Added 2026-11-13** | `/auto-sweep-rules`, `run_auto_sweeps` command; sweeps still flow through resolver + policy + approvals |
| Gas station (native-balance top-ups that defer, never fail) | Available | gasstation |
| Refund playbook, reconciliation halts, platform kill switch | Available | operations, hardening |

## Notifications & billing

| Feature | Status | Where |
|---|---|---|
| Webhooks: signed deliveries, retry ladder, dead letters, replay | Available | webhooks, `docs/api/webhooks.md` |
| **Webhook signing-secret rotation** | **Added 2026-11-13** | `POST /webhooks/endpoints/{id}/rotate-secret` |
| Plans, quotas, usage metering, fiat invoicing (off-platform collection) | Available | plans |

## Deliberately out of scope

- **UTXO chains beyond Bitcoin** — Bitcoin/UTXO implemented
  gated + disabled in Phase 19 (ADR 0010, P2WPKH-only design,
  mainnet refused, gates blocked). Other UTXO chains remain
  separate gated proposals.
- **Staking, NFTs, swaps/DEX, fiat on/off-ramps** — not part of
  the custody specification.
- **AML/KYT/sanctions screening** — excluded by spec; the manual
  blacklist is the compliance surface, always described as such.
- **Key refresh for cggmp24** — the pinned library has none; the
  compensating control (re-key + migrate) is a review decision,
  recorded in the MPC review package.
- **Signer transport identity** — per-node identity signatures
  + HTTPS peer enforcement implemented Phase 14; multi-host
  TLS/mesh rehearsal remains pre-production hardening. Bound-
  intent approval quorum implemented; chain payload
  reconstruction and independent review remain open.
- **Dashboard UI for the newest endpoints** — DONE 2026-11-13:
  Security view (2FA enrollment + the two-step login challenge),
  Address Book (with the allowlist-required toggle), Sweep
  Settings (sweep policy incl. destination mode, static
  destinations, auto-sweep rules), Deposit Policies, API-key
  IP-allowlist/expiry form fields and list display, webhook
  secret rotation, the withdrawal-policy minimum field, and the
  gas-station top-up address column. Verified by vue-tsc + vite
  build and vitest (15 passed).

## External (not code)

Independent cryptographic review (now also covering
provisioning and this pass), penetration test, legal review,
funded live-testnet soaks, key ceremony and DR drills on real
infrastructure, and the written production approval decision.
Until then the signer gate stays off by default and Custodium
remains **not Production Approved**.

## Phase 17 additions (2026-12-07)

| Feature | Status | Where |
|---|---|---|
| Operations console (approvals queue with policy trace, intent bundles, rule sets, halts, treasury batches, reconciliation, platform halt, journal export) | Implemented + Tested locally; browser E2E/screenshot unrun (no browser in cell) | dashboard Operations view |
| Wallet purpose/group labels (deposit/treasury/payout/reserve) | Implemented + Tested locally; hot/warm/cold enforcement not claimed | wallets 0005 |
| Python + TypeScript SDKs (HMAC vectors, error taxonomy, idempotent retries, webhook verification) | Implemented + Tested locally | `packages/sdk/` |
| Versioned OpenAPI contract + Postman collection + deprecation policy | Implemented | `packages/contracts/openapi/`, `docs/api/versioning.md` |
| Token-gated `/metrics` (aggregate counts, no tenant labels) | Implemented + Tested locally | `config/urls.py` |
| SSO/SCIM, wider webhook taxonomy, OTEL/alerting, PITR/DR drills | Not implemented / unrun — recorded in evidence matrix | `docs/security/phase-17-evidence-matrix.md` |

## Phase 18 additions (2026-12-07)

| Feature | Status | Where |
|---|---|---|
| Release gate registry + fail-closed evaluator (per-chain, sealed evidence, independence, expiry) | Implemented + Tested locally; all chains BLOCKED, zero evidence | `governance/release-gates.json`, `scripts/release_gates.py` |
| SBOM/provenance generation from lockfiles | Implemented + Tested | `scripts/generate_sbom.py`, `docs/security/sbom/` |
| Change management, rollback, release-notes template; synthetic tabletop records | Implemented (docs); synthetic drills satisfy no gate | `docs/operations/change-management.md`, `tabletop-drills.md` |
| Independent review RFP package | Ready to send, not sent | `docs/mpc/review/rfp-package.md` |
| Independent review/pentest/legal/infra/testnet/ceremony/launch decision | Not done — external/owner gates; production signing OFF | `docs/security/phase-18-evidence-matrix.md` |
