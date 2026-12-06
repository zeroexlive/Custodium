# ADR 0009: PostgreSQL Durable Workers Before Temporal

- **Status:** Accepted for Phase 15; NOT Production Approved
- **Date:** 2026-12-07
- **Phase scope:** Financial integrity and durable operations

## Context

ADR 0003 selected Temporal as the intended durable workflow
engine. The implemented system, however, already stores the
financial system of record and operation state in PostgreSQL.
Phase 15 needed immediate, verifiable protection against
concurrent limit bypass, duplicate dispatch, ambiguous
broadcast retry, lost terminal events, and stuck workers.

Introducing Temporal in the same phase would add a second
durable state system before the existing state machines,
idempotency keys, leases, and reconciliation rules were proven
under PostgreSQL concurrency. It would also risk treating
workflow history as a substitute for ledger and operation
records.

## Decision

For Phase 15, PostgreSQL remains the durable core:

1. Explicit operation state-transition tables guard lifecycle
   changes.
2. Row locks and conditional updates serialize limit checks,
   approvals, and dispatch claims.
3. Worker leases and heartbeats make process death recoverable;
   expired signing leases can be reclaimed.
4. Chain execution runs outside the operations-layer database
   transaction. Before retry or terminal failure, workers
   reconcile any existing chain transaction for the operation
   idempotency key; ambiguous broadcast is never assumed safe
   to resend.
5. A transactional outbox records terminal events with dedupe,
   leases, bounded retries, and backoff.
6. Idempotency keys and canonical intent fingerprints make
   duplicate delivery harmless or an explicit conflict.

Temporal remains a candidate orchestration layer for later
phases, especially long timers, operator visibility, and
multi-step chain qualification. If adopted, Temporal activities
must call the same idempotent service layer and PostgreSQL must
remain the financial system of record. Workflow payloads must
not contain key material, approval secrets, or mutable financial
instructions that bypass the persisted operation record.

## Consequences

- Phase 15 gains directly testable PostgreSQL concurrency and
  recovery semantics without a new stateful dependency.
- Operators still need database-backed stuck-operation queries
  and alerting; Temporal UI visibility is not available.
- Long approval/confirmation waits are handled by persisted
  timestamps and repeated worker passes rather than workflow
  timers.
- A future Temporal migration must prove that duplicate
  workflow/activity delivery cannot bypass leases, halts,
  policy decisions, or idempotency conflicts.

## Review triggers

Re-open this decision before production approval, when
operation volume or timer complexity exceeds worker polling,
when multi-host worker deployment is rehearsed, or when chain
qualification requires long-running orchestrated recovery.
