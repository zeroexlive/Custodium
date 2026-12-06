"""Phase 9 operations services: policy evaluation, the request
lifecycle, service-fee accounting, reconciliation halts, refunds,
and finance exports.

Safety invariants enforced here (on top of the chain pipelines):

- A reconciliation halt on a network refuses NEW withdrawals
  (fail closed) until a clean reconciliation clears it.
- Policy hard limits (single / daily velocity) reject at
  creation with the reason recorded — never silently queued.
- Maker-checker: a dashboard user who requested a withdrawal can
  never approve it; each approver acts at most once.
- The service fee is charged by journal at dispatch (before any
  chain execution) and reversed if the withdrawal later fails,
  so fee income never survives a failed payout.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.db.models import Q, Sum
from django.utils import timezone

from waas.modules.assets.models import Asset
from waas.modules.audit.models import AuditEvent
from waas.modules.blacklist import services as blacklist_services
from waas.modules.gasstation.services import GasTopUpPending
from waas.modules.ledger import services as ledger_services
from waas.modules.ledger.models import AccountType, JournalEntry
from waas.modules.networks.models import BlockchainNetwork
from waas.modules.organizations.models import Membership
from waas.modules.projects.models import Project
from waas.modules.wallets.models import Wallet

from . import dispatch
from . import policy as policy_engine
from .models import (
    ConsolidationSchedule,
    OutboxEvent,
    PlatformHalt,
    PolicyRuleSet,
    ReconciliationHalt,
    ScopedHalt,
    TreasuryBatch,
    WithdrawalApproval,
    WithdrawalPolicy,
    WithdrawalRequest,
)

APPROVER_ROLES = {
    Membership.Role.OWNER,
    Membership.Role.ADMINISTRATOR,
    Membership.Role.WITHDRAWAL_APPROVER,
}
REQUESTER_ROLES = APPROVER_ROLES | {Membership.Role.FINANCE_OPERATOR}


class OperationsError(Exception):
    """A business-rule refusal (policy, halt, state, permission)."""


class IdempotencyConflictError(OperationsError):
    """Same idempotency key, different canonical intent (A08)."""


# Explicit state transition table (Phase 15). Terminal states
# have no outgoing transitions; every lifecycle change goes
# through _transition so illegal jumps fail closed.
TRANSITIONS: dict[str, set[str]] = {
    WithdrawalRequest.Status.PENDING_POLICY: {
        WithdrawalRequest.Status.APPROVED,
        WithdrawalRequest.Status.REJECTED,
        WithdrawalRequest.Status.EXPIRED,
    },
    WithdrawalRequest.Status.APPROVED: {
        WithdrawalRequest.Status.SIGNING,
        WithdrawalRequest.Status.EXPIRED,
    },
    WithdrawalRequest.Status.SIGNING: {
        WithdrawalRequest.Status.APPROVED,  # gas deferral / lease reclaim
        WithdrawalRequest.Status.BROADCAST,
        WithdrawalRequest.Status.CONFIRMING,
        WithdrawalRequest.Status.COMPLETED,
        WithdrawalRequest.Status.FAILED,
    },
    WithdrawalRequest.Status.BROADCAST: {
        WithdrawalRequest.Status.CONFIRMING,
        WithdrawalRequest.Status.COMPLETED,
        WithdrawalRequest.Status.FAILED,
    },
    WithdrawalRequest.Status.CONFIRMING: {
        WithdrawalRequest.Status.COMPLETED,
        WithdrawalRequest.Status.FAILED,
    },
    WithdrawalRequest.Status.REJECTED: set(),
    WithdrawalRequest.Status.COMPLETED: set(),
    WithdrawalRequest.Status.FAILED: set(),
    WithdrawalRequest.Status.EXPIRED: set(),
}

APPROVAL_TTL = timedelta(hours=24)
DISPATCH_LEASE = timedelta(minutes=10)


def _transition(request: WithdrawalRequest, new_status: str) -> None:
    if new_status == request.status:
        return
    if new_status not in TRANSITIONS.get(request.status, set()):
        raise OperationsError(
            f"illegal withdrawal transition {request.status} -> {new_status}"
        )
    request.status = new_status


def intent_fingerprint(
    *, wallet_id, network_id, asset_id, destination_address: str,
    amount: int, external_reference: str = "",
) -> str:
    """Canonical fingerprint of a withdrawal intent (A08)."""
    canonical = {
        "wallet_id": str(wallet_id),
        "network_id": str(network_id),
        "asset_id": str(asset_id),
        "destination_address": destination_address,
        "amount": str(int(amount)),
        "external_reference": external_reference,
    }
    return hashlib.sha256(
        b"custodium-withdrawal-intent-v1\0"
        + json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _sync(target: WithdrawalRequest, source: WithdrawalRequest) -> WithdrawalRequest:
    """Copy persisted state back onto the caller's instance."""
    if target is not source:
        target.__dict__.update(source.__dict__)
    return target


def _request_fingerprint(request: WithdrawalRequest) -> str:
    return intent_fingerprint(
        wallet_id=request.wallet_id, network_id=request.network_id,
        asset_id=request.asset_id,
        destination_address=request.destination_address,
        amount=int(request.amount),
        external_reference=request.external_reference,
    )


# ---------------------------------------------------------------- policy


def resolve_policy(*, project: Project, asset: Asset) -> WithdrawalPolicy:
    """Asset-specific policy, else the project default, else an
    unsaved platform default (1 approval, no limits, no fee)."""
    specific = WithdrawalPolicy.objects.filter(project=project, asset=asset).first()
    if specific is not None:
        return specific
    default = WithdrawalPolicy.objects.filter(project=project, asset__isnull=True).first()
    if default is not None:
        return default
    return WithdrawalPolicy(project=project, asset=None, approvals_required=1)


def _daily_total(*, wallet: Wallet, asset: Asset) -> int:
    start = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)
    total = (
        WithdrawalRequest.objects.filter(
            wallet=wallet, asset=asset, created_at__gte=start
        )
        .exclude(
            status__in=[WithdrawalRequest.Status.REJECTED, WithdrawalRequest.Status.FAILED]
        )
        .aggregate(total=Sum("amount"))["total"]
    )
    return int(total or 0)


def _halt_active(network: BlockchainNetwork) -> bool:
    # Queried fresh every time: a cached related object would keep
    # a cleared halt (or miss a newly raised one).
    return ReconciliationHalt.objects.filter(network=network, active=True).exists()


def _assert_not_platform_halted(*, action: str) -> None:
    """Phase 12 kill switch: the global PlatformHalt refuses
    money movement platform-wide while active."""
    if PlatformHalt.is_active():
        raise OperationsError(f"{action} refused: platform halt is active (kill switch)")


def _velocity_totals(*, wallet: Wallet, asset: Asset) -> dict:
    """Already-committed outflow per velocity window. Caller must
    hold the wallet row lock (A03) so the total cannot change
    between check and insert."""
    now = timezone.now()
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    base = WithdrawalRequest.objects.filter(wallet=wallet, asset=asset).exclude(
        status__in=[
            WithdrawalRequest.Status.REJECTED,
            WithdrawalRequest.Status.FAILED,
            WithdrawalRequest.Status.EXPIRED,
        ]
    )
    return {
        "calendar_day": int(
            base.filter(created_at__gte=day_start).aggregate(t=Sum("amount"))["t"] or 0
        ),
        "rolling_24h": int(
            base.filter(created_at__gte=now - timedelta(hours=24)).aggregate(t=Sum("amount"))["t"]
            or 0
        ),
    }


def active_rule_sets(
    *, project: Project, wallet: Wallet, network: BlockchainNetwork, asset: Asset
) -> list[PolicyRuleSet]:
    """Active rule sets whose scope matches this context.
    Platform sets are mandatory and always included."""
    candidates = PolicyRuleSet.objects.filter(status=PolicyRuleSet.Status.ACTIVE).filter(
        Q(is_platform=True)
        | Q(organization_id=project.organization_id)
        | Q(project_id=project.id)
        | Q(wallet_id=wallet.id)
        | Q(network_id=network.id)
        | Q(asset_id=asset.id)
    )
    matched = []
    for rule_set in candidates:
        # A set scoped to several dimensions must match all of them.
        checks = [
            (rule_set.organization_id, project.organization_id),
            (rule_set.project_id, project.id),
            (rule_set.wallet_id, wallet.id),
            (rule_set.network_id, network.id),
            (rule_set.asset_id, asset.id),
        ]
        if all(scope is None or str(scope) == str(value) for scope, value in checks):
            matched.append(rule_set)
    return matched


def _scoped_halt_active(
    *, project: Project, wallet: Wallet, network: BlockchainNetwork
) -> ScopedHalt | None:
    scopes = [
        (ScopedHalt.Scope.PLATFORM, ""),
        (ScopedHalt.Scope.ORGANIZATION, str(project.organization_id)),
        (ScopedHalt.Scope.PROJECT, str(project.id)),
        (ScopedHalt.Scope.NETWORK, str(network.id)),
        (ScopedHalt.Scope.WALLET, str(wallet.id)),
    ]
    query = Q()
    for scope, scope_id in scopes:
        query |= Q(scope=scope, scope_id=scope_id)
    return ScopedHalt.objects.filter(query, active=True).first()


def _assert_not_halted(*, action: str, project, wallet, network) -> None:
    _assert_not_platform_halted(action=action)
    if _halt_active(network):
        raise OperationsError(
            f"withdrawals on {network.slug} are halted pending reconciliation"
        )
    halt = _scoped_halt_active(project=project, wallet=wallet, network=network)
    if halt is not None:
        raise OperationsError(
            f"{action} refused: {halt.scope} halt is active ({halt.reason})"
        )


# ---------------------------------------------------------------- create


@transaction.atomic
def create_withdrawal_request(
    *,
    wallet: Wallet,
    network: BlockchainNetwork,
    asset: Asset,
    destination_address: str,
    amount: int,
    idempotency_key: str,
    external_reference: str = "",
    requested_by_type: str = "api",
    requested_by_id: str = "",
) -> WithdrawalRequest:
    project = wallet.project
    # A03: serialise creation per wallet. The daily/velocity
    # totals and the insert happen under this row lock, so
    # concurrent creators cannot both pass a limit check.
    # Lock ordering: wallet -> request -> ledger accounts.
    Wallet.objects.select_for_update().get(pk=wallet.pk)
    fingerprint = intent_fingerprint(
        wallet_id=wallet.id, network_id=network.id, asset_id=asset.id,
        destination_address=destination_address, amount=amount,
        external_reference=external_reference,
    )
    existing = WithdrawalRequest.objects.filter(
        project=project, idempotency_key=idempotency_key
    ).first()
    if existing is not None:
        # A08: replay is only a replay when the intent matches.
        if existing.intent_fingerprint and existing.intent_fingerprint != fingerprint:
            raise IdempotencyConflictError(
                "idempotency key was already used with a different withdrawal intent"
            )
        if not existing.intent_fingerprint and _request_fingerprint(existing) != fingerprint:
            raise IdempotencyConflictError(
                "idempotency key was already used with a different withdrawal intent"
            )
        return existing
    if asset.network_id != network.id:
        raise OperationsError("asset does not belong to the network")
    if amount <= 0:
        raise OperationsError("amount must be positive")
    _assert_not_halted(
        action="withdrawal creation", project=project, wallet=wallet, network=network
    )
    if blacklist_services.is_blacklisted(
        address=destination_address, network=network, project=project
    ):
        raise OperationsError("destination address is blacklisted")
    destination_class = "external"
    from waas.modules.addressbook import services as addressbook_services

    if addressbook_services.is_allowlisted(
        project=project, network=network, address=destination_address
    ):
        destination_class = "allowlisted"
    elif project.withdrawal_allowlist_required:
        raise OperationsError(
            "destination address is not on this project's allowlist "
            "(destination address book)"
        )

    policy = resolve_policy(project=project, asset=asset)
    initiator_role = "api"
    if requested_by_type == "dashboard" and requested_by_id:
        membership = Membership.objects.filter(
            organization=project.organization, user_id=requested_by_id
        ).first()
        initiator_role = membership.role if membership else ""
    rule_sets = active_rule_sets(
        project=project, wallet=wallet, network=network, asset=asset
    )
    decision = None
    if rule_sets:
        decision = policy_engine.evaluate(
            [(rs.version_label, rs.rules) for rs in rule_sets],
            policy_engine.PolicyContext(
                operation="withdrawal",
                amount=amount,
                destination_class=destination_class,
                initiator_role=initiator_role,
                velocity_totals=_velocity_totals(wallet=wallet, asset=asset),
            ),
        )
    request = WithdrawalRequest(
        project=project,
        wallet=wallet,
        network=network,
        asset=asset,
        destination_address=destination_address,
        amount=amount,
        external_reference=external_reference,
        idempotency_key=idempotency_key,
        intent_fingerprint=fingerprint,
        requested_by_type=requested_by_type,
        requested_by_id=requested_by_id,
        service_fee=int(policy.service_fee_flat),
        policy_version=",".join(rs.version_label for rs in rule_sets),
        policy_decision=decision.as_dict() if decision else {},
        fee_max_amount=decision.fee_ceiling if decision else None,
    )
    # Hard policy limits reject immediately, with the reason kept.
    if decision is not None and decision.action == "deny":
        request.status = WithdrawalRequest.Status.REJECTED
        denied = [t["rule_id"] for t in decision.trace
                  if t["matched"] and t["action"] == "deny"]
        request.status_reason = f"policy: denied by rule(s) {', '.join(denied)}"[:500]
    elif policy.min_single_amount is not None and amount < int(policy.min_single_amount):
        request.status = WithdrawalRequest.Status.REJECTED
        request.status_reason = (
            f"policy: single-withdrawal minimum is {int(policy.min_single_amount)}"
        )
    elif policy.max_single_amount is not None and amount > int(policy.max_single_amount):
        request.status = WithdrawalRequest.Status.REJECTED
        request.status_reason = (
            f"policy: single-withdrawal limit is {int(policy.max_single_amount)}"
        )
    elif policy.daily_limit is not None and (
        _daily_total(wallet=wallet, asset=asset) + amount > int(policy.daily_limit)
    ):
        request.status = WithdrawalRequest.Status.REJECTED
        request.status_reason = "policy: daily velocity limit would be exceeded"
    else:
        legacy_required = (
            0
            if amount <= int(policy.auto_approve_below)
            else int(policy.approvals_required)
        )
        rule_required = decision.approvals_required if decision else 0
        required = max(legacy_required, rule_required)
        request.approvals_required = required
        request.status = (
            WithdrawalRequest.Status.APPROVED
            if required == 0
            else WithdrawalRequest.Status.PENDING_POLICY
        )
        if required:
            request.approvals_expires_at = timezone.now() + APPROVAL_TTL
    try:
        with transaction.atomic():
            request.save()
    except IntegrityError:
        # Concurrent duplicate won the unique constraint (A08).
        winner = WithdrawalRequest.objects.get(
            project=project, idempotency_key=idempotency_key
        )
        if (winner.intent_fingerprint or _request_fingerprint(winner)) != fingerprint:
            raise IdempotencyConflictError(
                "idempotency key was already used with a different withdrawal intent"
            ) from None
        return winner
    AuditEvent.record(
        "withdrawal.created",
        actor_user=None,
        organization=project.organization,
        project=project,
        metadata={
            "request": str(request.id),
            "status": request.status,
            "amount": str(amount),
            "asset": asset.symbol,
            "network": network.slug,
            "actor": f"{requested_by_type}:{requested_by_id}",
            "policy_version": request.policy_version,
        },
    )
    return request


# --------------------------------------------------------------- approvals


@transaction.atomic
def _record_approval_impl(
    *, request: WithdrawalRequest, approver, decision: str, note: str = ""
) -> WithdrawalRequest:
    # Lock the request row: concurrent approvers serialise, so
    # quorum counting and the terminal transition happen once.
    original = request
    request = WithdrawalRequest.objects.select_for_update().get(pk=request.pk)
    if request.status != WithdrawalRequest.Status.PENDING_POLICY:
        raise OperationsError(f"request is {request.status}, not pending policy")
    if (
        request.approvals_expires_at is not None
        and request.approvals_expires_at < timezone.now()
    ):
        _transition(request, WithdrawalRequest.Status.EXPIRED)
        request.status_reason = "approval window expired"
        request.save(update_fields=["status", "status_reason", "updated_at"])
        _sync(original, request)
        # Return a sentinel: raising inside the atomic block
        # would roll the expiry transition back. The public
        # wrapper raises after commit.
        return _ExpiredRefusal(request)
    fingerprint = request.intent_fingerprint or _request_fingerprint(request)
    if _request_fingerprint(request) != fingerprint:
        raise OperationsError(
            "withdrawal intent changed after creation; approvals are invalidated"
        )
    membership = Membership.objects.filter(
        organization=request.project.organization, user=approver
    ).first()
    if membership is None or membership.role not in APPROVER_ROLES:
        raise OperationsError("approver lacks a withdrawal approval role")
    if (
        request.requested_by_type == "dashboard"
        and request.requested_by_id == str(approver.id)
    ):
        raise OperationsError("maker-checker: the requester cannot approve their own withdrawal")
    try:
        with transaction.atomic():
            WithdrawalApproval.objects.create(
                request=request, approver=approver, decision=decision, note=note,
                intent_fingerprint=fingerprint,
            )
    except IntegrityError:
        raise OperationsError(
            "this approver has already decided on this request"
        ) from None
    if decision == WithdrawalApproval.Decision.REJECTED:
        _transition(request, WithdrawalRequest.Status.REJECTED)
        request.status_reason = f"rejected by approver {approver.id}"
    else:
        approvals = WithdrawalApproval.objects.filter(
            request=request, decision=WithdrawalApproval.Decision.APPROVED,
            intent_fingerprint=fingerprint,
        ).count()
        if approvals >= request.approvals_required:
            _transition(request, WithdrawalRequest.Status.APPROVED)
    request.save(update_fields=["status", "status_reason", "updated_at"])
    AuditEvent.record(
        f"withdrawal.{decision}",
        actor_user=approver,
        organization=request.project.organization,
        project=request.project,
        metadata={"request": str(request.id), "status": request.status},
    )
    return _sync(original, request)


class _ExpiredRefusal:
    def __init__(self, request):
        self.request = request


def record_approval(
    *, request: WithdrawalRequest, approver, decision: str, note: str = ""
) -> WithdrawalRequest:
    result = _record_approval_impl(
        request=request, approver=approver, decision=decision, note=note
    )
    if isinstance(result, _ExpiredRefusal):
        raise OperationsError("approval window has expired; request expired")
    return result


# ------------------------------------------------------------ fee handling


def _charge_service_fee(request: WithdrawalRequest) -> None:
    fee = int(request.service_fee)
    if fee <= 0 or request.service_fee_charged:
        return
    scope = request.wallet.external_customer_id or f"wallet:{request.wallet.id}"
    ledger_services.post_journal(
        project=request.project,
        asset=request.asset,
        entry_type=JournalEntry.EntryType.FEE,
        lines=[
            {
                "account": ledger_services.get_or_create_account(
                    project=request.project,
                    asset=request.asset,
                    account_type=AccountType.CUSTOMER_AVAILABLE,
                    external_ref=scope,
                ),
                "side": "debit",
                "amount": fee,
            },
            {
                "account": ledger_services.get_or_create_account(
                    project=request.project,
                    asset=request.asset,
                    account_type=AccountType.PLATFORM_FEES_PAYABLE,
                ),
                "side": "credit",
                "amount": fee,
            },
        ],
        idempotency_key=f"wd:{request.id}:service-fee",
        operation_type="withdrawal_fee",
        operation_id=str(request.id),
    )
    request.service_fee_charged = True
    request.save(update_fields=["service_fee_charged", "updated_at"])


def _reverse_service_fee(request: WithdrawalRequest) -> None:
    if not request.service_fee_charged:
        return
    original = JournalEntry.objects.filter(
        project=request.project, idempotency_key=f"wd:{request.id}:service-fee"
    ).first()
    if original is not None:
        ledger_services.reverse_entry(
            original=original,
            reason=f"withdrawal {request.id} failed; service fee reversed",
            idempotency_key=f"wd:{request.id}:service-fee:reversal",
        )
    request.service_fee_charged = False
    request.save(update_fields=["service_fee_charged", "updated_at"])


def _record_outbox(request: WithdrawalRequest) -> OutboxEvent:
    event, _ = OutboxEvent.objects.get_or_create(
        project=request.project,
        dedupe_key=f"wd:{request.id}:{request.status}",
        defaults={
            "event_type": f"withdrawal.{request.status}",
            "payload": {
                "withdrawal_id": str(request.id),
                "wallet_id": str(request.wallet_id),
                "network": request.network.slug,
                "asset": request.asset.symbol,
                "amount": str(int(request.amount)),
                "destination_address": request.destination_address,
                "tx_hash": request.chain_tx_hash,
                "status_reason": request.status_reason,
            },
        },
    )
    return event


def deliver_outbox_event(event: OutboxEvent, *, worker_id: str = "worker") -> bool:
    """Claim and deliver one outbox event at-least-once. The
    claim is a conditional update, so two workers cannot both
    deliver; a crash after claim leaves the lease to expire."""
    now = timezone.now()
    claimed = OutboxEvent.objects.filter(
        Q(pk=event.pk, status=OutboxEvent.Status.PENDING)
        & (Q(lease_expires_at__isnull=True) | Q(lease_expires_at__lt=now))
    ).update(
        lease_owner=worker_id,
        lease_expires_at=now + timedelta(minutes=5),
        attempts=event.attempts + 1,
    )
    if not claimed:
        return False
    event.refresh_from_db()
    from waas.modules.webhooks import services as webhook_services

    try:
        webhook_services.emit_event(
            project=event.project, event_type=event.event_type, data=event.payload
        )
    except Exception as exc:  # retry with backoff, never lose the event
        backoff = min(3600, 30 * (2 ** min(event.attempts, 7)))
        OutboxEvent.objects.filter(pk=event.pk).update(
            status=(
                OutboxEvent.Status.FAILED
                if event.attempts >= 10
                else OutboxEvent.Status.PENDING
            ),
            next_attempt_at=now + timedelta(seconds=backoff),
            lease_owner="", lease_expires_at=None,
            last_error=str(exc)[:500],
        )
        return False
    OutboxEvent.objects.filter(pk=event.pk).update(
        status=OutboxEvent.Status.DELIVERED, delivered_at=timezone.now(),
        lease_owner="", lease_expires_at=None, last_error="",
    )
    return True


def process_outbox(*, worker_id: str = "worker", limit: int = 100) -> int:
    now = timezone.now()
    due = OutboxEvent.objects.filter(
        status=OutboxEvent.Status.PENDING,
    ).filter(Q(next_attempt_at__isnull=True) | Q(next_attempt_at__lte=now))[:limit]
    return sum(1 for event in due if deliver_outbox_event(event, worker_id=worker_id))


def _emit_withdrawal_terminal(request: WithdrawalRequest) -> None:
    # Record in the outbox (same transaction as the state
    # change), then deliver immediately; if this process dies
    # first, the worker delivers it later — never lost, and the
    # dedupe key prevents a second event for the same state.
    event = _record_outbox(request)
    deliver_outbox_event(event)


# --------------------------------------------------------------- lifecycle


def claim_dispatch(
    *, request: WithdrawalRequest, worker_id: str = "worker"
) -> WithdrawalRequest:
    """Atomically claim an approved request for dispatch.

    One conditional update: exactly one worker wins. An expired
    lease on a SIGNING request may be reclaimed (the previous
    worker died); the caller must then reconcile any existing
    chain transaction before re-executing (ambiguous broadcast).
    """
    now = timezone.now()
    claimed = WithdrawalRequest.objects.filter(
        Q(pk=request.pk, status=WithdrawalRequest.Status.APPROVED)
        | Q(
            pk=request.pk,
            status=WithdrawalRequest.Status.SIGNING,
            lease_expires_at__lt=now,
        )
    ).update(
        status=WithdrawalRequest.Status.SIGNING,
        lease_owner=worker_id,
        lease_expires_at=now + DISPATCH_LEASE,
        dispatch_attempts=request.dispatch_attempts + 1,
        updated_at=now,
    )
    if not claimed:
        raise OperationsError("withdrawal is not claimable for dispatch")
    request.refresh_from_db()
    return request


def heartbeat_dispatch(
    *, request: WithdrawalRequest, worker_id: str = "worker"
) -> bool:
    return bool(
        WithdrawalRequest.objects.filter(
            pk=request.pk, status=WithdrawalRequest.Status.SIGNING,
            lease_owner=worker_id,
        ).update(lease_expires_at=timezone.now() + DISPATCH_LEASE)
    )


def _release_lease(request: WithdrawalRequest) -> None:
    request.lease_owner = ""
    request.lease_expires_at = None


def _dispatch_withdrawal_impl(
    *, request: WithdrawalRequest,
    factories: dispatch.Factories = dispatch.DEFAULT_FACTORIES,
    worker_id: str = "worker",
) -> WithdrawalRequest:
    """Claim, charge the fee, then run the family pipeline.

    Phase 15 durability: the claim and fee charge commit in a
    short transaction; chain execution (RPC/signing) runs with
    NO database transaction held; finalisation commits in a
    second short transaction. A crash between transitions
    leaves a leased SIGNING request that a later worker
    reclaims and reconciles before any re-execution.
    """
    with transaction.atomic():
        locked = WithdrawalRequest.objects.select_for_update().get(pk=request.pk)
        if locked.status not in (
            WithdrawalRequest.Status.APPROVED, WithdrawalRequest.Status.SIGNING
        ):
            raise OperationsError(f"request is {locked.status}, not approved")
        _assert_not_halted(
            action="withdrawal dispatch", project=locked.project,
            wallet=locked.wallet, network=locked.network,
        )
        request = claim_dispatch(request=locked, worker_id=worker_id)
        try:
            _charge_service_fee(request)
        except Exception as exc:  # e.g. fee exceeds the available balance
            _transition(request, WithdrawalRequest.Status.FAILED)
            request.status_reason = f"service fee charge failed: {exc}"[:500]
            request.last_error_class = "fee_charge"
            _release_lease(request)
            request.save()
            _emit_withdrawal_terminal(request)
            return request
    # --- no DB transaction held across chain execution ---
    # Ambiguous-broadcast safety: if a chain transaction already
    # exists for this request's idempotency key, reconcile it
    # instead of executing again.
    chain_tx = dispatch.existing_chain_tx(request)
    if chain_tx is None:
        try:
            chain_tx = dispatch.execute(request, factories=factories)
        except GasTopUpPending as exc:
            with transaction.atomic():
                request = WithdrawalRequest.objects.select_for_update().get(pk=request.pk)
                _transition(request, WithdrawalRequest.Status.APPROVED)
                request.status_reason = f"awaiting gas: {exc.reason}"[:500]
                request.last_error_class = "gas_pending"
                request.next_attempt_at = timezone.now() + timedelta(minutes=5)
                _release_lease(request)
                request.save()
                _reverse_service_fee(request)
            return request
        except Exception as exc:
            # A chain row may still have been created before the
            # failure (ambiguous broadcast): reconcile, don't fail
            # blindly and never resend.
            chain_tx = dispatch.existing_chain_tx(request)
            if chain_tx is None:
                with transaction.atomic():
                    request = WithdrawalRequest.objects.select_for_update().get(pk=request.pk)
                    _transition(request, WithdrawalRequest.Status.FAILED)
                    request.status_reason = f"dispatch error: {exc}"[:500]
                    request.last_error_class = type(exc).__name__[:64]
                    _release_lease(request)
                    request.save()
                    _reverse_service_fee(request)
                    _emit_withdrawal_terminal(request)
                return request
    with transaction.atomic():
        request = WithdrawalRequest.objects.select_for_update().get(pk=request.pk)
        family = dispatch.family_of(request.network)
        request.chain_family = family
        request.chain_tx_id = chain_tx.id
        request.chain_tx_hash = dispatch.chain_tx_hash(chain_tx, family)
        status = chain_tx.status
        if status in ("broadcast",):
            _transition(request, WithdrawalRequest.Status.BROADCAST)
        elif status == "dropped":
            _transition(request, WithdrawalRequest.Status.CONFIRMING)
            request.status_reason = "broadcast outcome unknown; tracking"
        elif status == "confirmed":
            _transition(request, WithdrawalRequest.Status.COMPLETED)
        else:  # failed / reverted at the pipeline level
            _transition(request, WithdrawalRequest.Status.FAILED)
            request.status_reason = getattr(chain_tx, "failure_reason", "") or status
            _reverse_service_fee(request)
        _release_lease(request)
        request.save()
        AuditEvent.record(
            "withdrawal.dispatched",
            actor_user=None,
            organization=request.project.organization,
            project=request.project,
            metadata={
                "request": str(request.id),
                "family": family,
                "chain_status": status,
                "status": request.status,
            },
        )
        if request.status in (
            WithdrawalRequest.Status.COMPLETED, WithdrawalRequest.Status.FAILED
        ):
            _emit_withdrawal_terminal(request)
    return request


def _refresh_withdrawal_impl(
    *, request: WithdrawalRequest,
    factories: dispatch.Factories = dispatch.DEFAULT_FACTORIES,
) -> WithdrawalRequest:
    """Advance an in-flight request from its chain transaction.
    The chain confirm call runs outside any DB transaction."""
    if request.status not in (
        WithdrawalRequest.Status.BROADCAST,
        WithdrawalRequest.Status.CONFIRMING,
    ):
        return request
    if not request.chain_family or request.chain_tx_id is None:
        return request
    model = dispatch.chain_tx_model(request.chain_family)
    chain_tx = model.objects.filter(id=request.chain_tx_id).first()
    if chain_tx is None:
        return request
    chain_tx = dispatch.confirm(chain_tx, network=request.network, factories=factories)
    with transaction.atomic():
        request = WithdrawalRequest.objects.select_for_update().get(pk=request.pk)
        if request.status not in (
            WithdrawalRequest.Status.BROADCAST,
            WithdrawalRequest.Status.CONFIRMING,
        ):
            return request
        request.chain_tx_hash = (
            dispatch.chain_tx_hash(chain_tx, request.chain_family)
            or request.chain_tx_hash
        )
        if chain_tx.status == "confirmed":
            _transition(request, WithdrawalRequest.Status.COMPLETED)
            fee = dispatch.chain_tx_fee(chain_tx, request.chain_family)
            if fee is not None:
                request.actual_fee = fee
                request.fee_asset = Asset.objects.filter(
                    network=request.network, token_standard="native"
                ).first()
        elif chain_tx.status == "reverted":
            _transition(request, WithdrawalRequest.Status.FAILED)
            request.status_reason = (
                getattr(chain_tx, "failure_reason", "") or "reverted on-chain"
            )
            _reverse_service_fee(request)
        else:
            _transition(request, WithdrawalRequest.Status.CONFIRMING)
        request.save()
        if request.status in (
            WithdrawalRequest.Status.COMPLETED, WithdrawalRequest.Status.FAILED
        ):
            AuditEvent.record(
                f"withdrawal.{request.status}",
                actor_user=None,
                organization=request.project.organization,
                project=request.project,
                metadata={
                    "request": str(request.id),
                    "actual_fee": str(request.actual_fee),
                },
            )
            _emit_withdrawal_terminal(request)
    return request


def dispatch_withdrawal(
    *, request: WithdrawalRequest,
    factories: dispatch.Factories = dispatch.DEFAULT_FACTORIES,
    worker_id: str = "worker",
) -> WithdrawalRequest:
    return _sync(
        request,
        _dispatch_withdrawal_impl(
            request=request, factories=factories, worker_id=worker_id
        ),
    )


def refresh_withdrawal(
    *, request: WithdrawalRequest,
    factories: dispatch.Factories = dispatch.DEFAULT_FACTORIES,
) -> WithdrawalRequest:
    return _sync(
        request, _refresh_withdrawal_impl(request=request, factories=factories)
    )


# ----------------------------------------------------------------- refunds


@transaction.atomic
def record_refund(
    *, request: WithdrawalRequest, amount: int, actor, reason: str
) -> WithdrawalRequest:
    """Operational refund playbook: credit a completed withdrawal
    back to the customer as an explicit ADJUSTMENT journal (e.g.
    the destination returned the funds, or an operations error is
    being corrected). True single-entry reversals stay available
    via the ledger's reverse_entry; a refund spans the settlement,
    so it is booked as its own balanced adjustment. Never edits
    history."""
    original = request
    request = WithdrawalRequest.objects.select_for_update().get(pk=request.pk)
    if request.status != WithdrawalRequest.Status.COMPLETED:
        raise OperationsError("only completed withdrawals can be refunded")
    if amount <= 0 or int(request.refunded_amount) + amount > int(request.amount):
        raise OperationsError("refund exceeds the unrefunded remainder")
    scope = request.wallet.external_customer_id or f"wallet:{request.wallet.id}"
    count = JournalEntry.objects.filter(
        project=request.project,
        idempotency_key__startswith=f"wd:{request.id}:refund:",
    ).count()
    ledger_services.post_journal(
        project=request.project,
        asset=request.asset,
        entry_type=JournalEntry.EntryType.ADJUSTMENT,
        lines=[
            {
                "account": ledger_services.get_or_create_account(
                    project=request.project,
                    asset=request.asset,
                    account_type=AccountType.CUSTODY_ONCHAIN,
                ),
                "side": "debit",
                "amount": amount,
            },
            {
                "account": ledger_services.get_or_create_account(
                    project=request.project,
                    asset=request.asset,
                    account_type=AccountType.CUSTOMER_AVAILABLE,
                    external_ref=scope,
                ),
                "side": "credit",
                "amount": amount,
            },
        ],
        idempotency_key=f"wd:{request.id}:refund:{count + 1}",
        operation_type="withdrawal_refund",
        operation_id=str(request.id),
        reason=reason,
    )
    request.refunded_amount = int(request.refunded_amount) + amount
    request.save(update_fields=["refunded_amount", "updated_at"])
    AuditEvent.record(
        "withdrawal.refunded",
        actor_user=actor,
        organization=request.project.organization,
        project=request.project,
        metadata={"request": str(request.id), "amount": str(amount), "reason": reason},
    )
    return _sync(original, request)


# ------------------------------------------------------------------ halts


def apply_reconciliation_report(*, network: BlockchainNetwork, report: dict) -> bool:
    """Raise/clear the network halt from a reconciliation report.
    Returns True if the network is halted after this call."""
    unbalanced = [a for a in report.get("assets", []) if not a["balanced"]]
    halt, _ = ReconciliationHalt.objects.get_or_create(network=network)
    if unbalanced:
        halt.active = True
        halt.reason = "; ".join(
            f"{a['asset']}: expected {a['expected_custody']} vs ledger {a['ledger_custody']}"
            for a in unbalanced
        )
        halt.raised_at = timezone.now()
        halt.cleared_at = None
        halt.save()
        return True
    if halt.active:
        halt.active = False
        halt.cleared_at = timezone.now()
        halt.save()
    return False


# ----------------------------------------------------------------- exports


def export_journal_csv(*, project: Project, days: int = 30) -> str:
    """Finance export: journal entries with their lines for a
    project, as CSV (integer amounts, ISO timestamps)."""
    since = timezone.now() - timedelta(days=days)
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(
        [
            "entry_id", "created_at", "entry_type", "asset", "operation_type",
            "operation_id", "idempotency_key", "account_type", "external_ref",
            "side", "amount",
        ]
    )
    entries = (
        JournalEntry.objects.filter(project=project, created_at__gte=since)
        .select_related("asset")
        .prefetch_related("lines__account")
        .order_by("created_at", "id")
    )
    for entry in entries:
        for line in entry.lines.all():
            writer.writerow(
                [
                    str(entry.id),
                    entry.created_at.isoformat(),
                    entry.entry_type,
                    entry.asset.symbol,
                    entry.operation_type,
                    entry.operation_id,
                    entry.idempotency_key,
                    line.account.account_type,
                    line.account.external_ref,
                    line.side,
                    str(int(line.amount)),
                ]
            )
    return out.getvalue()


# ------------------------------------------------- Phase 15 policy sets


def _scope_kwargs(scope: str, *, organization=None, project=None, wallet=None,
                  network=None, asset=None) -> dict:
    if scope == "platform":
        return {"is_platform": True}
    mapping = {
        "organization": ("organization", organization),
        "project": ("project", project),
        "wallet": ("wallet", wallet),
        "network": ("network", network),
        "asset": ("asset", asset),
    }
    if scope not in mapping or mapping[scope][1] is None:
        raise OperationsError(f"scope {scope} requires its target")
    field, value = mapping[scope]
    return {field: value}


@transaction.atomic
def create_policy_rule_set(
    *, scope: str, rules: list, created_by, organization=None, project=None,
    wallet=None, network=None, asset=None,
) -> PolicyRuleSet:
    """Create a draft rule set; version is next for its scope."""
    normalised = policy_engine.validate_rules(rules)
    kwargs = _scope_kwargs(
        scope, organization=organization, project=project, wallet=wallet,
        network=network, asset=asset,
    )
    siblings = PolicyRuleSet.objects.select_for_update().filter(**kwargs)
    version = (siblings.order_by("-version").values_list("version", flat=True).first() or 0) + 1
    rule_set = PolicyRuleSet.objects.create(
        version=version, rules=normalised, created_by=created_by, **kwargs
    )
    AuditEvent.record(
        "policy.ruleset_created", actor_user=created_by,
        organization=organization or (project.organization if project else None),
        project=project,
        metadata={"rule_set": str(rule_set.id), "scope": rule_set.scope_label,
                  "version": version},
    )
    return rule_set


@transaction.atomic
def activate_policy_rule_set(
    *, rule_set: PolicyRuleSet, actor
) -> PolicyRuleSet:
    """Dual approval: the creator can never activate their own
    rule set. Activation supersedes the scope's active set."""
    rule_set = PolicyRuleSet.objects.select_for_update().get(pk=rule_set.pk)
    if rule_set.status != PolicyRuleSet.Status.DRAFT:
        raise OperationsError(f"rule set is {rule_set.status}, not draft")
    if rule_set.created_by_id == actor.id:
        raise OperationsError(
            "dual approval: the creator cannot activate their own rule set"
        )
    scope_filter = {
        field: getattr(rule_set, field)
        for field in ("is_platform", "organization", "project", "wallet", "network", "asset")
    }
    previous = (
        PolicyRuleSet.objects.select_for_update()
        .filter(status=PolicyRuleSet.Status.ACTIVE, **scope_filter)
        .first()
    )
    if previous is not None:
        previous.status = PolicyRuleSet.Status.SUPERSEDED
        previous.save(update_fields=["status", "updated_at"])
        rule_set.supersedes = previous
    rule_set.status = PolicyRuleSet.Status.ACTIVE
    rule_set.activated_by = actor
    rule_set.activated_at = timezone.now()
    rule_set.save()
    AuditEvent.record(
        "policy.ruleset_activated", actor_user=actor,
        organization=rule_set.organization
        or (rule_set.project.organization if rule_set.project else None),
        project=rule_set.project,
        metadata={"rule_set": str(rule_set.id), "scope": rule_set.scope_label,
                  "version": rule_set.version},
    )
    return rule_set


@transaction.atomic
def rollback_policy_rule_set(
    *, rule_set: PolicyRuleSet, actor
) -> PolicyRuleSet:
    """Safe rollback: copy an old version into a new draft that
    still needs dual approval. History is never rewritten."""
    kwargs = {
        field: getattr(rule_set, field)
        for field in ("is_platform", "organization", "project", "wallet", "network", "asset")
    }
    siblings = PolicyRuleSet.objects.select_for_update().filter(**kwargs)
    version = (siblings.order_by("-version").values_list("version", flat=True).first() or 0) + 1
    draft = PolicyRuleSet.objects.create(
        version=version, rules=rule_set.rules, created_by=actor, **kwargs
    )
    AuditEvent.record(
        "policy.ruleset_rollback_drafted", actor_user=actor,
        organization=rule_set.organization
        or (rule_set.project.organization if rule_set.project else None),
        project=rule_set.project,
        metadata={"from_version": rule_set.version, "draft": str(draft.id)},
    )
    return draft


def simulate_policy(
    *, project: Project, wallet: Wallet, network: BlockchainNetwork,
    asset: Asset, amount: int, destination_class: str = "external",
    initiator_role: str = "", operation: str = "withdrawal",
    extra_rule_sets: list[PolicyRuleSet] | None = None,
) -> dict:
    """Explainable simulation against active (+ optional draft)
    rule sets. Read-only: nothing is persisted."""
    rule_sets = active_rule_sets(
        project=project, wallet=wallet, network=network, asset=asset
    )
    labels = [(rs.version_label, rs.rules) for rs in rule_sets]
    for rs in extra_rule_sets or []:
        labels.append((rs.version_label + " (draft)", rs.rules))
    if not labels:
        return {"action": "legacy_policy", "approvals_required": None,
                "fee_ceiling": None, "matched_rule_ids": [], "trace": []}
    decision = policy_engine.evaluate(
        labels,
        policy_engine.PolicyContext(
            operation=operation, amount=amount,
            destination_class=destination_class,
            initiator_role=initiator_role,
            velocity_totals=_velocity_totals(wallet=wallet, asset=asset),
        ),
    )
    return decision.as_dict()


# --------------------------------------------------- Phase 15 halts


@transaction.atomic
def create_scoped_halt(*, scope: str, scope_id: str, reason: str, actor) -> ScopedHalt:
    if scope not in ScopedHalt.Scope.values:
        raise OperationsError(f"unknown halt scope {scope}")
    if not reason.strip():
        raise OperationsError("a reason is required to raise a halt")
    if scope == ScopedHalt.Scope.PLATFORM:
        scope_id = ""
    elif not scope_id:
        raise OperationsError(f"{scope} halt requires a scope id")
    try:
        with transaction.atomic():
            halt = ScopedHalt.objects.create(
                scope=scope, scope_id=scope_id, reason=reason.strip()[:500],
                created_by=actor,
            )
    except IntegrityError:
        raise OperationsError("an active halt already exists for this scope") from None
    AuditEvent.record(
        "operator.scoped_halt_created", actor_user=actor,
        metadata={"scope": scope, "scope_id": scope_id, "reason": halt.reason},
    )
    return halt


@transaction.atomic
def release_scoped_halt(*, halt: ScopedHalt, reason: str, actor) -> ScopedHalt:
    """Safe release: reason required, different actor than the
    creator for non-platform scopes is not required, but every
    release is audited with both identities."""
    if not reason.strip():
        raise OperationsError("a reason is required to release a halt")
    halt = ScopedHalt.objects.select_for_update().get(pk=halt.pk)
    if not halt.active:
        raise OperationsError("halt is not active")
    halt.active = False
    halt.released_by = actor
    halt.release_reason = reason.strip()[:500]
    halt.released_at = timezone.now()
    halt.save()
    AuditEvent.record(
        "operator.scoped_halt_released", actor_user=actor,
        metadata={"scope": halt.scope, "scope_id": halt.scope_id,
                  "reason": halt.release_reason,
                  "created_by": str(halt.created_by_id)},
    )
    return halt


# ---------------------------------------------- Phase 15 treasury


@transaction.atomic
def create_treasury_batch(
    *, project: Project, withdrawal_ids: list, label: str, actor
) -> TreasuryBatch:
    """Group approved withdrawals into a batch. Each member
    keeps its own intent/approvals; the batch moves no money."""
    requests = list(
        WithdrawalRequest.objects.select_for_update().filter(
            id__in=withdrawal_ids, project=project
        )
    )
    if len(requests) != len(set(map(str, withdrawal_ids))):
        raise OperationsError("batch contains unknown withdrawals")
    for item in requests:
        if item.status != WithdrawalRequest.Status.APPROVED:
            raise OperationsError("only approved withdrawals can be batched")
        if item.batch_id is not None:
            raise OperationsError("withdrawal already belongs to a batch")
    batch = TreasuryBatch.objects.create(
        project=project, label=label[:200], created_by=actor
    )
    WithdrawalRequest.objects.filter(id__in=[r.id for r in requests]).update(batch=batch)
    AuditEvent.record(
        "treasury.batch_created", actor_user=actor,
        organization=project.organization, project=project,
        metadata={"batch": str(batch.id), "members": len(requests)},
    )
    return batch


@transaction.atomic
def approve_treasury_batch(*, batch: TreasuryBatch, actor) -> TreasuryBatch:
    batch = TreasuryBatch.objects.select_for_update().get(pk=batch.pk)
    if batch.status != TreasuryBatch.Status.OPEN:
        raise OperationsError(f"batch is {batch.status}, not open")
    if batch.created_by_id == actor.id:
        raise OperationsError("dual approval: batch creator cannot approve it")
    batch.status = TreasuryBatch.Status.APPROVED
    batch.approved_by = actor
    batch.save(update_fields=["status", "approved_by", "updated_at"])
    AuditEvent.record(
        "treasury.batch_approved", actor_user=actor,
        organization=batch.project.organization, project=batch.project,
        metadata={"batch": str(batch.id)},
    )
    return batch


def consolidation_due(
    *, schedule: ConsolidationSchedule, balance: int
) -> dict:
    """Pure due-check: threshold, reserve and interval. The
    sweep itself still goes through the registered resolver/
    static destination — the schedule holds no destination."""
    now = timezone.now()
    interval_elapsed = (
        schedule.last_run_at is None
        or schedule.last_run_at + timedelta(hours=schedule.interval_hours) <= now
    )
    sweepable = max(balance - int(schedule.reserve_amount), 0)
    due = bool(
        schedule.enabled and interval_elapsed
        and sweepable >= int(schedule.threshold_amount)
    )
    return {
        "due": due,
        "sweepable_amount": str(sweepable),
        "threshold_amount": str(int(schedule.threshold_amount)),
        "reserve_amount": str(int(schedule.reserve_amount)),
        "interval_elapsed": interval_elapsed,
    }


# ------------------------------------------- Phase 14 intent wiring


def _asset_identity(asset: Asset) -> str:
    identity = asset.contract_or_mint_address or "native"
    return f"{asset.network.slug}:{identity}"


def build_withdrawal_intent(
    *, request: WithdrawalRequest, signing_payload_hash: str,
    payload_hash: str, nonce_or_sequence: str,
) -> dict:
    """Build the Phase 14 bound intent for an approved
    withdrawal, carrying the Phase 15 policy version and fee
    ceiling. Django cannot approve it: approval signatures come
    from the independent approval domain as an opaque bundle."""
    from waas.modules.mpcsigner.intent import build_intent
    from waas.modules.wallets.models import Address

    family = dispatch.family_of(request.network)
    curve = "ecdsa" if family in ("evm", "tron") else "ed25519"
    source = Address.objects.filter(
        wallet=request.wallet, network=request.network,
        status=Address.Status.ACTIVE,
    ).first()
    if source is None:
        raise OperationsError("wallet has no active source address on this network")
    native = Asset.objects.filter(
        network=request.network, token_standard="native"
    ).first()
    fee_asset_id = (
        _asset_identity(native) if native else f"{request.network.slug}:native"
    )
    return build_intent(
        operation_id=str(request.id),
        tenant_id=str(request.project.organization_id),
        project_id=str(request.project_id),
        wallet_id=str(request.wallet_id),
        key_id=f"wallet-{request.wallet_id}-{curve}",
        network=request.network.slug,
        asset_id=_asset_identity(request.asset),
        operation="withdrawal",
        source_address=source.address,
        destination_address=request.destination_address,
        amount=str(int(request.amount)),
        fee_asset_id=fee_asset_id,
        fee_max_amount=str(int(request.fee_max_amount or 0)),
        payload_hash=payload_hash,
        signing_payload_hash=signing_payload_hash,
        policy_version=request.policy_version or "legacy",
        nonce_or_sequence=nonce_or_sequence,
    )


@transaction.atomic
def persist_bound_intent(
    *, request: WithdrawalRequest, intent: dict, approval_bundle: list
) -> WithdrawalRequest:
    """Persist intent + opaque approval bundle BEFORE signing
    (persist-before-sign ordering). Bundle shape is validated;
    signatures are verified by signer nodes, never by Django."""
    from waas.modules.mpcsigner.intent import intent_hash

    if not isinstance(approval_bundle, list) or not approval_bundle:
        raise OperationsError("approval bundle must be a non-empty list")
    for entry in approval_bundle:
        if (
            not isinstance(entry, dict)
            or not entry.get("authority_id")
            or not entry.get("signature")
        ):
            raise OperationsError(
                "approval bundle entries need authority_id and signature"
            )
    request = WithdrawalRequest.objects.select_for_update().get(pk=request.pk)
    if request.status in (
        WithdrawalRequest.Status.COMPLETED,
        WithdrawalRequest.Status.FAILED,
        WithdrawalRequest.Status.REJECTED,
        WithdrawalRequest.Status.EXPIRED,
    ):
        raise OperationsError(f"request is {request.status}; intent cannot be attached")
    if intent.get("operation_id") != str(request.id):
        raise OperationsError("intent operation_id does not match this withdrawal")
    if intent.get("amount") != str(int(request.amount)):
        raise OperationsError("intent amount does not match this withdrawal")
    if intent.get("destination_address") != request.destination_address:
        raise OperationsError("intent destination does not match this withdrawal")
    request.bound_intent = intent
    request.bound_intent_hash = intent_hash(intent)
    request.approval_bundle = approval_bundle
    request.save(update_fields=["bound_intent", "bound_intent_hash",
                                "approval_bundle", "updated_at"])
    AuditEvent.record(
        "withdrawal.intent_persisted", actor_user=None,
        organization=request.project.organization, project=request.project,
        metadata={"request": str(request.id),
                  "intent_hash": request.bound_intent_hash,
                  "approvals": len(approval_bundle)},
    )
    return request
