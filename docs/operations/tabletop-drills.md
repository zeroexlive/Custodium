# Tabletop Drill Records — SYNTHETIC (Phase 18)

> **These are synthetic, paper-only exercises.** No infrastructure was
> touched, no halt was activated, no shares exist. These records do
> **not** satisfy the `incident-drill-real` or `key-ceremony-real-shares`
> release gates and must never be presented as drill evidence. Their
> purpose is to find runbook gaps before real drills are possible.

Date: 2026-12-07. Facilitator/scribe: Phase 18 implementation run.
Participants: none external (single-operator paper exercise — itself a
gap: real drills require named IC, custody lead, platform lead,
forensics lead, comms lead, scribe; see `docs/security/incident-response.md`).

## Drill 1 — Suspected signer compromise (SEV-1)

Scenario: monitoring shows signing sessions no valid request explains.
Walked: platform halt first (incident-response §0/§2), no signing
attempts, isolate signer hosts without wiping, revoke inter-service
secrets, inventory sessions vs audited intents (payload-hash match),
plan re-key + fund migration (cggmp24 has no refresh), tenant
notification before resuming.
Gaps found: (a) no deployed monitoring exists to produce the detection
signal — detection sources are design-only until Phase 18 infra gate;
(b) session-inventory tooling across signer nodes is manual;
(c) tenant-notification templates do not exist yet.

## Drill 2 — Deep reorg with credited deposits (SEV-2)

Scenario: reconciliation halts a network; credited deposits flip to
reorged_out. Walked: automatic network halt, independent explorer
confirmation, ledger REVERSAL verification, trial balance to zero,
halt cleared only after a clean full confirmation window (§3).
Gaps found: (a) second-provider/explorer verification is procedural,
not automated; (b) customer-communication threshold for reversed
credits undefined; (c) per-wallet reconciliation exists (Phase 15)
but network-wide report remains staff-API only.

## Drill 3 — Sweep-resolver compromise (SEV-1)

Scenario: tenant resolver returns an attacker address. Walked:
tenant disables endpoint, review every awaiting_approval/resolved
sweep snapshot before processing resumes, reject unexpected
destinations, completed wrong-destination sweep treated as chain-level
loss (§5). Static-mode projects unaffected by resolver compromise but
depend on dashboard account security.
Gaps found: (a) no bulk snapshot-review UI — Operations console shows
approvals, but a dedicated sweep-snapshot review queue is missing;
(b) resolver response-change alerting (hash timeline exists) has no
paging path until observability gate closes.

## Key-ceremony tabletop (synthetic)

Walked `docs/operations/key-ceremony.md` end-to-end on paper: roles
(administrator ≠ share holders ≠ witness), air-gapped environment,
artifact hash verification, DKG, fingerprint cross-check, test-network
quorum signature, transcript signing, per-domain encrypted backup,
quarterly restore drill, loss-of-≥2-shares consequence stated.
Gaps found: (a) ceremony tooling transcript format not yet defined as
a schema; (b) HSM/KMS envelope choice per operator domain undecided;
(c) approval-authority key issuance/custody (Phase 14) needs its own
ceremony procedure before any real ceremony.
No ceremony was performed and no shares were generated.
