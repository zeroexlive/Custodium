# Custodium MPC Services

Status: **Implemented + Tested locally; NOT Security Reviewed,
NOT Production Approved. Production signing is disabled** and
must stay disabled until independent cryptographic review,
signer deployment review, and realistic testnet testing pass.
Nothing here should custody real assets.

- `crates/signer_service` — one binary per threshold
  participant: cggmp24 alpha ECDSA + FROST Ed25519 ceremonies,
  encrypted share storage, bound-intent approval-quorum
  authorization, per-node peer identity, health-aware quorum
  selection, key lifecycle states, CLI-only encrypted
  backup/restore. See `docs/architecture/production-signer.md`,
  ADR 0008, and `docs/security/phase-14-evidence-matrix.md`.
- `crates/eval_harness` — Phase 3 protocol evaluation harness.
- Other crates (`signing_policy`, `secure_transport`,
  `key_management`, `coordinator`, `threshold_*`, `signer`,
  `shared`) — fail-closed skeleton / pure validation logic from
  Phase 0; they are not the production path.
- No fake/mock signing, no single-key fallback, no shares in
  the application database, logs, or API responses.
