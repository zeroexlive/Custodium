# RFP Package — Independent Cryptographic & Security Review

Status: **ready to send; not sent.** No reviewer has been contacted.
Production signing stays OFF until Engagement A closes with no open
critical/high findings, remediation is retested, and the owner takes
the separate named written launch decision per chain
(`governance/release-gates.json`).

This package supersedes the framing of `commissioning-brief.md`
(2026-11-12) where the system has since changed; `scope.md` questions
remain authoritative and are extended below.

## Engagement A — Threshold cryptography + authorization review

Scope: everything in `scope.md` §A–§B, plus the Phase 14–16
implementation that did not exist when the brief was written:

1. **cggmp24 alpha risk** — `cggmp24 =0.7.0-alpha.2` (+ keygen,
   paillier-zk, fast-paillier/rug-GMP) in the production signer
   service, not only the evaluation harness. Alpha-line changes vs
   the Kudelski-audited cggmp21 code; RUSTSEC-2025-0127 presignature
   issue class applicability; no key refresh, no identifiable abort —
   assess compensating controls and re-key/migrate procedure
   (ADR 0008). Explicit go/no-go on the alpha pin for real value.
2. **FROST** — `frost-ed25519`/`frost-core` 3.0.0 vs the NCC-audited
   line; DKG identifier assignment and proof-of-knowledge usage.
3. **Independent authorization domain** (Phase 14/16) — canonical
   bound intent, approval-authority quorum verified by every
   participating signer, single-use consumed-intent registry,
   blind-signing refusal, per-chain prepared-facts verification and
   fee bounds (incl. the weaker TON gross-attach bound, A11).
   Question: can a compromised application alone authorize arbitrary
   signing? Review the approval-authority trust roots, rotation,
   revocation, and custody assumptions.
4. **Peer identity/transport** — per-node Ed25519 identity signatures
   bound to party/recipient/method/path/timestamp/nonce/body hash,
   replay cache, HTTPS enforcement; in-binary mTLS/multi-host mesh
   is **not** implemented — assess the deployment-termination model.
5. **Key lifecycle & recovery** — lifecycle states, typed conflicts,
   partial-DKG recovery_required, per-node AEAD-encrypted backup
   bundles with manifest, CLI-only restore into empty store.
6. **Resource bounds** — session/inbox/registry/tombstone limits,
   deadlines, admission control under adversarial load.

Deliverable: severity-rated report answering every scope question,
explicit not-examined statement, remediation retest.

## Engagement B — Platform penetration test

Black-box + authenticated testing of the deployed-shape system:
multi-tenant API (HMAC + dashboard auth), tenant isolation, policy
engine and approval workflows, sweep resolver/static destinations
(SSRF surface), webhook delivery, ledger append-only enforcement,
operations console, SDKs, kill switches/halts, deployment topology
(`docs/operations/deployment-6-server.md`). Deliverable: findings
with reproduction evidence, severity ratings, retest window.

## Evidence provided to reviewers

- Full source (public repo) at a named commit; walkthrough call.
- Phase 13–18 evidence matrices (`docs/security/`), threat model,
  ADRs 0001–0009, access matrix, release gate registry.
- Pin record + `Cargo.lock`; SBOMs + provenance
  (`docs/security/sbom/`, generated from lockfiles).
- Test evidence with exact counts, including what is **unrun**:
  funded testnet qualification, browser E2E, multi-host rehearsal,
  cargo audit, real-infrastructure drills. Reviewers should treat
  every "Implemented + Tested locally" claim as exactly that.

## Ground rules

- Findings reported to the owner unfiltered, via private channel;
  remediation responses appended, never edited into reviewer text.
- A clean report alone does not enable signing; per-chain launch
  decisions and bounded-pilot authorization are separate gates.
- Coordinated disclosure for upstream findings follows upstream
  policies.
- Quote separately or together: named reviewers + track record,
  fixed/capped price, start date, duration, report format, severity
  taxonomy, retest policy, evidence needed beyond this package.
