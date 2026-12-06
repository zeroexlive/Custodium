"""Phase 9 financial operations: withdrawal policy, the
withdrawal request lifecycle, approvals, and reconciliation halts.

The chain modules (Phases 4–8) move value; this module owns the
*business* lifecycle around them, per the Phase 0 API design:
`pending_policy → approved → signing → broadcast → confirming →
completed | failed | rejected`. Business approval quorum (here)
is deliberately distinct from the MPC signing threshold.
"""

from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models

from waas.modules.assets.models import Asset
from waas.modules.networks.models import BlockchainNetwork
from waas.modules.organizations.models import Organization
from waas.modules.projects.models import Project
from waas.modules.wallets.models import Wallet


class WithdrawalPolicy(models.Model):
    """Per-project withdrawal policy; a row with `asset = NULL` is
    the project default, an asset row overrides it for that asset.

    Amounts are integer base units of the relevant asset. A NULL
    limit means "no limit". `service_fee_flat` is charged in the
    withdrawn asset (see services for the accounting).
    """

    project = models.ForeignKey(
        Project, on_delete=models.CASCADE, related_name="withdrawal_policies"
    )
    asset = models.ForeignKey(
        Asset,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="withdrawal_policies",
    )
    min_single_amount = models.DecimalField(
        max_digits=78, decimal_places=0, null=True, blank=True
    )
    max_single_amount = models.DecimalField(
        max_digits=78, decimal_places=0, null=True, blank=True
    )
    daily_limit = models.DecimalField(
        max_digits=78, decimal_places=0, null=True, blank=True
    )
    approvals_required = models.PositiveSmallIntegerField(default=1)
    auto_approve_below = models.DecimalField(
        max_digits=78, decimal_places=0, default=0
    )  # amounts <= this need no approvals
    service_fee_flat = models.DecimalField(
        max_digits=78, decimal_places=0, default=0
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["project", "asset"], name="withdrawal_policy_unique"
            )
        ]


class WithdrawalRequest(models.Model):
    class Status(models.TextChoices):
        PENDING_POLICY = "pending_policy"
        APPROVED = "approved"
        REJECTED = "rejected"
        SIGNING = "signing"
        BROADCAST = "broadcast"
        CONFIRMING = "confirming"
        COMPLETED = "completed"
        FAILED = "failed"
        EXPIRED = "expired"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(
        Project, on_delete=models.PROTECT, related_name="withdrawal_requests"
    )
    wallet = models.ForeignKey(
        Wallet, on_delete=models.PROTECT, related_name="withdrawal_requests"
    )
    network = models.ForeignKey(
        BlockchainNetwork, on_delete=models.PROTECT, related_name="withdrawal_requests"
    )
    asset = models.ForeignKey(
        Asset, on_delete=models.PROTECT, related_name="withdrawal_requests"
    )
    destination_address = models.CharField(max_length=128)
    amount = models.DecimalField(max_digits=78, decimal_places=0)
    external_reference = models.CharField(max_length=200, blank=True)
    idempotency_key = models.CharField(max_length=200)
    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.PENDING_POLICY
    )
    status_reason = models.TextField(blank=True)
    requested_by_type = models.CharField(max_length=16, default="api")  # api|dashboard
    requested_by_id = models.CharField(max_length=64, blank=True)
    approvals_required = models.PositiveSmallIntegerField(default=1)
    service_fee = models.DecimalField(max_digits=78, decimal_places=0, default=0)
    service_fee_charged = models.BooleanField(default=False)
    # Link to the chain-module transaction that executed this request.
    chain_family = models.CharField(max_length=16, blank=True)  # evm|tron|solana|ton
    chain_tx_id = models.BigIntegerField(null=True, blank=True)
    chain_tx_hash = models.CharField(max_length=128, blank=True)
    actual_fee = models.DecimalField(
        max_digits=78, decimal_places=0, null=True, blank=True
    )
    fee_asset = models.ForeignKey(
        Asset,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="fee_for_withdrawals",
    )
    refunded_amount = models.DecimalField(max_digits=78, decimal_places=0, default=0)
    # Phase 15: canonical intent fingerprint for idempotency-conflict
    # detection (A08), the policy decision that admitted this
    # request, and the approval deadline. Approvals bind to the
    # fingerprint; editing the intent invalidates them.
    intent_fingerprint = models.CharField(max_length=64, blank=True, default="")
    policy_version = models.CharField(max_length=64, blank=True, default="")
    policy_decision = models.JSONField(default=dict, blank=True)
    fee_max_amount = models.DecimalField(
        max_digits=78, decimal_places=0, null=True, blank=True
    )
    approvals_expires_at = models.DateTimeField(null=True, blank=True)
    # Phase 14 bound-intent material persisted before signing.
    # The approval bundle is opaque to Django (no approval keys).
    bound_intent = models.JSONField(default=dict, blank=True)
    bound_intent_hash = models.CharField(max_length=64, blank=True, default="")
    approval_bundle = models.JSONField(default=list, blank=True)
    # Durable dispatch lease (worker claim/heartbeat, Phase 15).
    lease_owner = models.CharField(max_length=128, blank=True, default="")
    lease_expires_at = models.DateTimeField(null=True, blank=True)
    dispatch_attempts = models.PositiveIntegerField(default=0)
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    last_error_class = models.CharField(max_length=64, blank=True, default="")
    batch = models.ForeignKey(
        "TreasuryBatch", on_delete=models.PROTECT, null=True, blank=True,
        related_name="withdrawals",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["project", "idempotency_key"],
                name="withdrawal_request_idempotency_unique",
            ),
            models.CheckConstraint(
                condition=models.Q(amount__gt=0), name="withdrawal_request_amount_positive"
            ),
        ]

    def __str__(self) -> str:  # pragma: no cover - display only
        return f"WithdrawalRequest({self.id}, {self.status})"


class WithdrawalApproval(models.Model):
    class Decision(models.TextChoices):
        APPROVED = "approved"
        REJECTED = "rejected"

    request = models.ForeignKey(
        WithdrawalRequest, on_delete=models.CASCADE, related_name="approvals"
    )
    approver = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="withdrawal_approvals"
    )
    decision = models.CharField(max_length=16, choices=Decision.choices)
    note = models.CharField(max_length=500, blank=True)
    # The exact intent this approval authorises (Phase 15).
    intent_fingerprint = models.CharField(max_length=64, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["request", "approver"], name="withdrawal_approval_once_per_user"
            )
        ]


class ReconciliationHalt(models.Model):
    """A fail-closed halt on outflows for a network whose latest
    reconciliation showed an unexplained discrepancy. Raised and
    cleared by the `run_reconciliation` command; while active,
    new withdrawals on the network are refused."""

    network = models.OneToOneField(
        BlockchainNetwork, on_delete=models.CASCADE, related_name="reconciliation_halt"
    )
    active = models.BooleanField(default=False)
    reason = models.TextField(blank=True)
    raised_at = models.DateTimeField(null=True, blank=True)
    cleared_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)


class PlatformHalt(models.Model):
    """Phase 12 kill switch: a single global row. While active,
    withdrawal/sweep creation and dispatch refuse platform-wide
    (in addition to per-network ReconciliationHalts). Toggled
    only by staff operators, always with a reason, always
    audited."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1)
    active = models.BooleanField(default=False)
    reason = models.CharField(max_length=500, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    @classmethod
    def is_active(cls) -> bool:
        row = cls.objects.filter(pk=1).first()
        return bool(row and row.active)


# ------------------------------------------------------------- Phase 15


class PolicyRuleSet(models.Model):
    """Versioned deterministic policy rules (Phase 15).

    Scope is exactly one of: platform (``is_platform``), an
    organization, a project, a wallet, a network, or an asset.
    Platform rule sets are mandatory: tenant rule sets can only
    add restrictions, never override a platform deny (deny
    precedence in the engine). Lifecycle: draft -> active
    (dual approval: activator != creator) -> superseded.
    Rollback creates a new draft copy of an old version, which
    itself needs dual approval — history is never rewritten.
    """

    class Status(models.TextChoices):
        DRAFT = "draft"
        ACTIVE = "active"
        SUPERSEDED = "superseded"
        REJECTED = "rejected"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    is_platform = models.BooleanField(default=False)
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, null=True, blank=True,
        related_name="policy_rule_sets",
    )
    project = models.ForeignKey(
        Project, on_delete=models.CASCADE, null=True, blank=True,
        related_name="policy_rule_sets",
    )
    wallet = models.ForeignKey(
        Wallet, on_delete=models.CASCADE, null=True, blank=True,
        related_name="policy_rule_sets",
    )
    network = models.ForeignKey(
        BlockchainNetwork, on_delete=models.CASCADE, null=True, blank=True,
        related_name="policy_rule_sets",
    )
    asset = models.ForeignKey(
        Asset, on_delete=models.CASCADE, null=True, blank=True,
        related_name="policy_rule_sets",
    )
    version = models.PositiveIntegerField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.DRAFT)
    rules = models.JSONField(default=list)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name="policy_rule_sets_created",
    )
    activated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
        related_name="policy_rule_sets_activated",
    )
    activated_at = models.DateTimeField(null=True, blank=True)
    supersedes = models.ForeignKey(
        "self", on_delete=models.PROTECT, null=True, blank=True,
        related_name="superseded_by",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-version"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(is_platform=True, organization__isnull=True, project__isnull=True,
                             wallet__isnull=True, network__isnull=True, asset__isnull=True)
                    | models.Q(is_platform=False)
                ),
                name="policy_ruleset_platform_scope_exclusive",
            ),
        ]

    @property
    def scope_label(self) -> str:
        if self.is_platform:
            return "platform"
        for name in ("organization", "project", "wallet", "network", "asset"):
            value = getattr(self, f"{name}_id")
            if value:
                return f"{name}:{value}"
        return "unscoped"

    @property
    def version_label(self) -> str:
        return f"{self.scope_label}@v{self.version}"


class ScopedHalt(models.Model):
    """Fail-closed halt at platform/org/project/network/wallet
    scope (Phase 15), complementing PlatformHalt and the
    per-network ReconciliationHalt. Release requires a reason
    and is audited; halts never auto-expire."""

    class Scope(models.TextChoices):
        PLATFORM = "platform"
        ORGANIZATION = "organization"
        PROJECT = "project"
        NETWORK = "network"
        WALLET = "wallet"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    scope = models.CharField(max_length=16, choices=Scope.choices)
    scope_id = models.CharField(max_length=64, blank=True, default="")  # "" for platform
    active = models.BooleanField(default=True)
    reason = models.CharField(max_length=500)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="halts_created"
    )
    released_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
        related_name="halts_released",
    )
    release_reason = models.CharField(max_length=500, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    released_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["scope", "scope_id"],
                condition=models.Q(active=True),
                name="scoped_halt_one_active_per_scope",
            )
        ]


class OutboxEvent(models.Model):
    """Transactional outbox (Phase 15): business events are
    recorded in the same transaction as the state change and
    delivered at-least-once by a worker with a lease. The
    dedupe key makes redelivery after a crash safe."""

    class Status(models.TextChoices):
        PENDING = "pending"
        DELIVERED = "delivered"
        FAILED = "failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(
        Project, on_delete=models.CASCADE, related_name="outbox_events"
    )
    event_type = models.CharField(max_length=64)
    dedupe_key = models.CharField(max_length=200)
    payload = models.JSONField(default=dict)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    attempts = models.PositiveIntegerField(default=0)
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    lease_owner = models.CharField(max_length=128, blank=True, default="")
    lease_expires_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=500, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    delivered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["project", "dedupe_key"], name="outbox_dedupe_unique"
            )
        ]


class TreasuryBatch(models.Model):
    """Approved batch of individually traceable withdrawal
    intents (Phase 15). The batch never moves money itself:
    each member withdrawal keeps its own policy decision,
    approvals, fingerprint and lifecycle."""

    class Status(models.TextChoices):
        OPEN = "open"
        APPROVED = "approved"
        CLOSED = "closed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(
        Project, on_delete=models.PROTECT, related_name="treasury_batches"
    )
    label = models.CharField(max_length=200, blank=True, default="")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.OPEN)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name="treasury_batches_created",
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
        related_name="treasury_batches_approved",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class ConsolidationSchedule(models.Model):
    """Treasury consolidation schedule (Phase 15): when a
    wallet's balance of an asset reaches the threshold and the
    interval has elapsed, a sweep through the registered
    resolver/static destination is due. The schedule holds no
    destination — destination rules are unchanged."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(
        Project, on_delete=models.CASCADE, related_name="consolidation_schedules"
    )
    wallet = models.ForeignKey(
        Wallet, on_delete=models.CASCADE, related_name="consolidation_schedules"
    )
    network = models.ForeignKey(
        BlockchainNetwork, on_delete=models.PROTECT,
        related_name="consolidation_schedules",
    )
    asset = models.ForeignKey(
        Asset, on_delete=models.PROTECT, related_name="consolidation_schedules"
    )
    threshold_amount = models.DecimalField(max_digits=78, decimal_places=0)
    reserve_amount = models.DecimalField(max_digits=78, decimal_places=0, default=0)
    interval_hours = models.PositiveIntegerField(default=24)
    enabled = models.BooleanField(default=True)
    last_run_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name="consolidation_schedules_created",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(threshold_amount__gt=0),
                name="consolidation_threshold_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(reserve_amount__gte=0),
                name="consolidation_reserve_nonnegative",
            ),
        ]
