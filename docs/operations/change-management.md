# Change Management, Versioning, Rollback (Phase 18)

## Versioning

- Platform releases: `MAJOR.MINOR.PATCH`. MAJOR = breaking API or
  migration requiring operator action; MINOR = additive features;
  PATCH = fixes. Pre-1.0 while production signing is off; 1.0 requires
  the Phase 18 gates for at least one chain plus the named written
  launch decision.
- API compatibility and deprecation follow `docs/api/versioning.md`.
  SDKs version independently (semver) against the OpenAPI contract.
- Every release names its exact commit, lockfile hashes
  (`docs/security/sbom/provenance.json`), and gate-evaluator output.
  A release with any chain BLOCKED must say so in its notes.

## Change rules

- One verified commit per phase; branch + PR; no merging unverified
  work. Signer/MPC, ledger, policy, and sweep-destination changes
  require the full test suite on SQLite **and** PostgreSQL plus
  evidence-matrix updates.
- Migrations must be additive or ship with a documented
  forward-recovery procedure; never edit a released migration.
- No change may enable production signing, mainnet assets, or
  unapproved extensions (Bitcoin, AML/KYT) as a side effect. Such
  enablement is a separate, named, written owner decision gated by
  `governance/release-gates.json`.
- Security fixes: private channel first (see `SECURITY.md`), generic
  public wording, regression test included.

## Rollback runbook

1. **Stop the money first** if funds could move incorrectly:
   platform halt (`docs/operations/incident-response.md` §0), then
   scoped halts per network/wallet as needed.
2. **Code rollback**: redeploy the previous release artifact (exact
   commit recorded in its release notes). Never roll back by editing
   history or hand-patching production.
3. **Database**: prefer forward-fix. Additive migrations stay in
   place during code rollback. Destructive migrations require the
   pre-release backup + PITR point recorded at deploy time; restoring
   is an incident-commander decision with reconciliation afterwards.
4. **Signer tier**: roll back node binaries only as a set, with the
   platform halt active; share stores are never rolled back or copied
   between domains. Suspected share compromise is not a rollback —
   it is re-key + migrate (incident-response §2).
5. **Verify**: health/readiness, reconciliation clean on every
   network, indexer cursors advancing, webhook backlog draining.
6. **Resume** per incident-response §7 (second operator, audited).
   Record timeline, cause, and follow-ups in the incident record.

## Release notes template

```markdown
# Custodium <version> — <date>
Commit: <sha>  Lockfiles: <provenance.json sha256>
Gate status: <evaluator output summary — chains BLOCKED/ELIGIBLE>
Production signing: OFF (unless named written decision <ref>)

## Changes
- ...

## Migrations / operator actions
- ...

## Verification (exact)
- Backend SQLite: X passed / Y skipped; PostgreSQL: X / Y
- Dashboard: typecheck, N tests, build; SDKs: N + N
- Audits: pip-audit <result>; npm audit <result/unrun+why>;
  cargo audit <result/unrun+why>

## Known limitations / not claimed
- ...
```
