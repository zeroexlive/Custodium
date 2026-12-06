# Phase 14 Evidence Matrix — MPC Authorization & Key Lifecycle

Base: `main` at `31ad5ea` (Phase 13 merge). Maturity taxonomy:
Planned / Implemented / Tested / Security Reviewed /
Production Approved. Nothing in this phase is Security
Reviewed or Production Approved; production signing remains
disabled and the independent cryptographic review is still the
exit gate (not commissioned). Synthetic keys only.

| ID | Status after Phase 14 | Implementation | Evidence |
|---|---|---|---|
| A01 signer authorization | Implemented + Tested locally; exit open (external review, chain payload reconstruction) | Bound intent + approval-authority quorum verified by every participating signer; exact signing-payload hash; expiry/policy-version checks; persisted consumed-intent registry; blind signing refused in Rust and Django client | Rust unit tests (quorum, duplicate, tamper, wrong payload, expiry, revoked/unconfigured); service test (no approvals 403, tampered destination 403, replay refused); Django authorized-forwarding + blind-refusal tests |
| A02 peer transport trust | Implemented + Tested locally; multi-host/TLS rehearsal open | Per-node Ed25519 identity signatures bound to party index, recipient, method, path, timestamp, nonce, body hash; bounded replay cache; envelope sender must match identity; HTTPS peer URLs enforced (loopback HTTP explicit test allowance); distinct API/cluster/admin tokens | Identity unit tests (impersonation/redirect/body tamper fail, replay, URL policy); 3-node service tests over signed transport |
| A06 fixed quorum selection | Implemented + Tested locally | Health-aware quorum selection (signed internal health probe), explicit signer set still validated; Django client no longer fixes first-t parties | Selection unit tests; service test kills party 1 and signs with quorum [0,2] |
| A07 resource/session bounds | Implemented + Tested locally (unit level) | Bounded inbox queues/session registry/tombstones/replay cache/operation registry, concurrent-session semaphore, body size cap, session deadlines, duplicate session/intent refusal, FROST stash bound + duplicate package refusal, quorum-only FROST broadcast | Unit tests for replay/URL/quorum; service tests; load/chaos evidence remains Phase 16–18 (A13) |
| A09 provisioning conflicts | Implemented + Tested locally | Typed error codes/statuses, idempotent create (200 same parameters, 409 conflict/generating/recovery_required), async provisioning operations, lifecycle states with validated transitions, partial DKG marks recovery_required, Django lifecycle mirror + migration 0004 | Service test idempotent/conflict; Django provisioning suite; migration check |
| A12 crypto dependencies | Partial | ADR 0008 records alpha risk, cggmp21 rejection, review exit criteria; pins unchanged (no new crypto dependency: approval/peer identity reuse pinned frost-ed25519 key format) | cargo-audit still not executed (tool not installed); committed SBOM snapshots still stale; clippy pedantic inventory recorded in AGENTS.md |
| Recovery | Implemented + Tested locally | Per-node AEAD-encrypted backup bundle with SHA-256 manifest, restore only into empty store, CLI-only (never API), consumed-intent registry included | Store unit test round-trip/tamper/non-empty refusal; lost-node threshold rehearsal with real ceremony shares still open |

## Explicitly not done / not claimed

- Independent cryptographic/security review (Phase 14 exit).
- Per-chain transaction reconstruction from intent fields in
  the signer (Phase 16); the signer binds the exact approved
  signing payload hash but does not yet re-derive chain
  payloads. Signing therefore stays disabled.
- Multi-host mTLS/mesh rehearsal; HTTPS peer URL enforcement is
  code-level, TLS termination is deployment work.
- Approval-authority issuance/custody workflow and Phase 15
  policy-engine intent production; Django forwards bundles, it
  cannot create approvals.
- Key refresh/reshare (cggmp24 alpha has none); re-key/migrate
  decision recorded in ADR 0008.
- cargo-audit run and fresh SBOM snapshots.
