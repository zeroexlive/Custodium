# Post-roadmap hardening and launch plan

Status: planned; not Security Reviewed or Production Approved. Baseline: main `12a5a87c5c17174bd7fa7f540ab58c70b028188d`, CI run [43584821527](https://github.com/zeroexlive/Custodium/actions/runs/43584821527). Scope is a targeted audit, not independent assurance.

| Workstream | Acceptance criteria |
|---|---|
| Phase 13: Repeatable verification | PostgreSQL and SQLite CI, locked dependencies, deploy checks, security/dependency scans, concurrency tests; immutable run evidence |
| Phase 14: MPC hardening | Authenticated encrypted peer links, independent signing authorization, key lifecycle and quorum resilience reviewed; adversarial and recovery tests |
| Phase 15: Financial integrity | Concurrent ledger and withdrawal policy tests, idempotent retry and failure recovery, reconciliation across all chain families |
| Phase 16: Chain verification | Funded testnet round trips on all five chains, finality/reorg and fee reconciliation, documented TON limitations addressed |
| Phase 17: Integration and operations | Account lifecycle and SDK integration tests, monitoring, deployment and disaster recovery rehearsals, operator runbooks |
| Phase 18: Launch decision | Independent crypto review, penetration test and legal review complete, bounded pilot approved in writing; no real-value custody before sign-off |

Do not expand product scope into AML/KYT or UTXO chains without an explicit product decision. Do not activate production signing during this work. Sensitive findings and remediation evidence belong in private security channels, not public issues.
