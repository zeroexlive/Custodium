# ADR 0008 — Independent signer authorization and alpha-library risk

Status: Accepted for implementation (Phase 14, 2026-12-06).
Supersedes the candidate designation in ADR 0004. Production
signing remains **disabled**; nothing here is Security Reviewed
or Production Approved.

## Context

ADR 0004 designated cggmp21 as the threshold-ECDSA candidate.
That designation is obsolete: cggmp21 is rejected at any version
(CVE-2025-66016 / RUSTSEC-2025-0129 and the unpatched
presignature issue RUSTSEC-2025-0127; see
`docs/mpc/phase-3-evaluation.md`). The implemented signer uses
`cggmp24 =0.7.0-alpha.2` (alpha, no key refresh, no
identifiable abort, rug/GMP backend) and `frost-ed25519 =3.0.0`
(RFC 9591; the NCC audit covered an earlier release line, not
this artifact). No comparative evaluation of another
threshold-ECDSA library exists on record.

Before Phase 14 the signer accepted a bare digest/message from
any holder of the API token and peer messages from any holder
of the shared cluster token (findings A01/A02).

## Decision

1. **Bound intent + independent approval quorum.** Every
   signing request carries a canonical version-1 intent
   (tenant/project/wallet/key, network, asset identity,
   operation, source, destination, integer amount, fee bound,
   payload hash, exact signing-payload hash, policy version,
   nonce/sequence, short expiry) and signatures from a quorum
   of approval authorities whose Ed25519 verifying keys are
   configured on each signer node. Each participating signer
   verifies the intent, quorum, expiry, policy version and
   exact payload hash locally and burns the intent id in a
   persisted consumed registry. Django holds no approval keys;
   a compromised Django/API token alone cannot obtain a
   signature. Blind digest/message signing is refused.
2. **Per-node peer identity.** Node-to-node requests are signed
   with the sending node's own identity key and verified
   against the key configured for that party index, with
   timestamp window and bounded nonce replay cache. The cluster
   token is a second factor only. Peer URLs must be HTTPS
   (plain HTTP loopback is an explicit local-test allowance);
   TLS termination/mesh remains a deployment requirement and
   multi-host rehearsal is still open.
3. **Alpha risk is explicit, not accepted for production.**
   cggmp24 alpha remains a candidate for review only. Exit
   criteria before any real-value activation: independent
   cryptographic review of the pinned alpha (including
   aux-info reuse, presignature prohibition, identifiable-abort
   absence, rug/GMP side-channel posture), a key-refresh or
   re-key/migrate decision, cargo-audit/RustSec evidence, and
   per-chain payload reconstruction checks (Phase 16). Any
   protocol-library upgrade re-triggers review. Shares are
   never reinterpreted across protocols.
4. **Key lifecycle is explicit.** Keys move
   requested → generating → active → suspended/retired, with
   recovery_required on partial DKG; only active keys sign.
   Recovery is per-node encrypted backup/restore by local
   operator action only, never through an API.

## Consequences

- Chain dispatch paths that only have a bare digest/message now
  fail closed until the Phase 15 policy workflow supplies
  intents and approval bundles.
- Approval-authority key custody, rotation and quorum
  governance become operational requirements (validity windows
  and revocation are supported in signer configuration).
- Signer configuration grows: admin token, peer identity key
  file, peer public keys, approval policy file. Absent
  approval policy = signing disabled.
