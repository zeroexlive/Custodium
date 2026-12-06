# Reproducible Builds & Provenance (Phase 18)

## What is pinned

- Backend: `apps/backend/uv.lock` (locked installs; Python 3.12).
- Dashboard: `apps/dashboard/package-lock.json` (`npm ci`, no fallback).
- MPC workspace: `services/mpc/Cargo.lock` + `rust-toolchain.toml`
  (exact toolchain pin; `cargo --locked`).
- SBOMs + provenance are generated from these lockfiles only:
  `python3 scripts/generate_sbom.py` (deterministic, stdlib-only;
  `--check` verifies committed SBOMs match lockfiles and exits 2 if
  stale). `docs/security/sbom/provenance.json` records lockfile
  SHA-256s, component counts, generator version, and git HEAD.

## Verification procedure (per release)

1. Clean checkout of the release commit.
2. `python3 scripts/generate_sbom.py --check` — SBOMs match lockfiles.
3. Backend: locked sync, full suite on SQLite and PostgreSQL,
   `makemigrations --check`, production deploy checks.
4. Dashboard: `npm ci`, typecheck, tests, production build; record
   build artifact hashes.
5. Rust: `cargo build --locked --release` with the pinned toolchain;
   record binary hashes. (Not run in the Phase 18 environment: no
   cargo tooling there — recorded unrun, not assumed.)
6. Dependency audits for the exact lockfiles (pip-audit / npm audit /
   cargo audit); unresolved critical/high findings block the
   `dependency-audit-clean` gate.
7. `python3 scripts/release_gates.py` with the release evidence
   records; attach output to the release notes.

## Honest limits

- Bit-for-bit reproducible binaries are **not** claimed: timestamps,
  paths, and toolchain variance are not yet controlled (no
  SOURCE_DATE_EPOCH discipline, no hermetic build environment).
  What is reproducible today is the dependency inventory and the
  verification procedure above.
- Signed release artifacts are not yet produced; signing releases
  requires key custody decisions that belong with the key-ceremony
  gate, not before it.
