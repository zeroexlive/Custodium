# Phase 15 Evidence Matrix — Financial Integrity & Policy Engine

Base: `main` at `544ff7a` (Phase 14 merge, PR #31). Maturity
taxonomy: Planned / Implemented / Tested / Security Reviewed /
Production Approved. Nothing in this phase is Security Reviewed
or Production Approved. Production signing remains disabled;
synthetic data only; no mainnet or real funds.

| ID / area | Status after Phase 15 | Implementation | Evidence |
|---|---|---|---|
| A03 withdrawal-limit concurrency | Implemented + Tested locally on PostgreSQL | Wallet row lock before limit/velocity evaluation; documented lock order wallet → request → ledger accounts; approval row lock; dispatch conditional claim; ledger savepoint-safe idempotency and single-reversal DB constraint | PostgreSQL concurrency tests: 10 concurrent withdrawals against a 100 daily limit accept exactly 3×30=90; concurrent approvals record exactly quorum; one dispatch claim winner; concurrent journal conflict |
| A08 idempotency intent conflict | Implemented + Tested locally | Canonical withdrawal intent fingerprint; same key + same intent replays, changed amount/destination conflicts (HTTP 409); sweep, reservation, and journal replay conflicts | SQLite + PostgreSQL tests, including 8 concurrent duplicates producing one row and 6 concurrent changed intents producing one success + five conflicts |
| Deterministic policy rules | Implemented + Tested locally | Pure rule engine; platform/org/project/wallet/network/asset scopes; operation, source/destination class, amount, rolling/calendar velocity, UTC time window, initiator roles, fee ceiling; deny precedence, largest quorum, fail-closed no-match; integer strings only, no FX | Policy-engine unit tests and rule-set integration tests |
| Policy lifecycle | Implemented + Tested locally | Versioned draft/active/superseded/rejected rule sets; creator cannot activate; step-up API activation; rollback creates a new draft; simulation returns explainable trace | Dual-activation, platform-deny override, rollback, and simulation tests |
| Approval binding | Implemented + Tested locally | Approval expiry, intent fingerprint on each approval, mutated intent refused, maker-checker and one decision per approver retained | Expiry and mutated-intent tests; concurrent approval test |
| Durable operations | Implemented + Tested locally | Explicit withdrawal transition table; dispatch leases/heartbeats/reclaim; no operations-layer DB transaction across chain execution; existing chain transaction reconciled before retry/failure; transactional outbox with lease/backoff/dedupe; worker expiry/reclaim/outbox processing | Lease, outbox, operations, webhook, and concurrency tests |
| Scoped halts | Implemented + Tested locally | Platform/org/project/network/wallet halts, duplicate-active refusal, audited release with reason, step-up API | Scoped-halt test |
| Treasury controls | Partially implemented + Tested locally | Approved batches of individually traceable approved withdrawals with dual approval; consolidation schedules and due calculation without a destination field; policy fee ceilings | Batch and consolidation-due tests. Liquidity dashboards, budget alerts, automated consolidation execution, and broader gas-station policy remain open |
| Sweep/gas invariants | Implemented + Tested locally for touched paths | Sweep creation honours scoped halts and idempotency conflicts; sweep approval row lock; resolver/static destination invariant unchanged; no destination accepted in sweep requests | Existing sweep/gas suites pass. Full treasury/gas budget and alerting scope is not claimed complete |
| Reconciliation | Implemented + Tested locally | Existing network/asset report retained; new per-wallet/network/asset report compares observed deposits minus confirmed outbound chain transactions with the wallet-scope ledger customer claim; reorged-out deposits excluded; shared external scope disclosed | Wallet reconciliation test covers balanced and unbalanced states |
| Phase 14 intent supply | Partial | Policy version and fee ceiling are stored on withdrawals; bound-intent builder and opaque approval-bundle persistence validate operation/amount/destination before signing; Django holds no approval keys | Bound-intent build/persist/bundle-validation test. Chain sign sites do not yet consume the persisted intent/bundle end-to-end; per-chain payload reconstruction remains Phase 16 and signing remains disabled/fail-closed |

## Verification recorded for this phase

Exact final counts are recorded in `AGENTS.md` after the full
SQLite and PostgreSQL runs. PostgreSQL concurrency tests are
skipped on SQLite by design and must not be reported as passed
from a SQLite run.

## Explicitly not done / not claimed

- Independent cryptographic/security review; production signing
  remains off.
- End-to-end consumption of bound intents/approval bundles at
  every chain sign site, including final Solana/TON fee-bound
  proof. This is Phase 16 chain qualification work; dispatch
  must remain fail-closed where the signer requires a bundle.
- Dashboard UI for the new policy/halt/batch controls. Backend
  APIs exist; the dashboard was not changed in this phase.
- Full treasury liquidity visibility, budget alerts, automated
  consolidation execution, and complete gas-station funding-limit
  policy.
- Temporal workflow implementation. ADR 0009 records the
  decision to keep PostgreSQL state machines, leases, and outbox
  as the durable core for now.
- Chain pipelines still contain internal DB transactions around
  parts of build/sign/broadcast, and sweep/gas processing still
  needs claim/lease and cap-race hardening. The operations layer
  no longer holds its transaction across chain execution, but
  full pipeline transaction splitting remains open.
- Live-chain, testnet-soak, multi-host, load/chaos, and
  production deployment evidence.
