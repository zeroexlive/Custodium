"""Phase 9 financial-operations API: withdrawal requests,
approvals, policy management, and the finance export.

Tenant context always comes from the authenticated identity
(machine key → its project; dashboard user → membership), never
from the request body (Phase 1 discipline). Dispatch itself is
worker-driven (`process_withdrawals`), not API-triggered.
"""

from __future__ import annotations

from django.http import HttpResponse
from ninja import Router, Schema
from ninja.errors import HttpError

from waas.api.authentication import AnyAuth, DashboardAuth
from waas.api.context import has_any_scope, is_machine, resolve_project
from waas.modules.assets.models import Asset
from waas.modules.audit.models import AuditEvent
from waas.modules.networks.models import BlockchainNetwork
from waas.modules.organizations.models import Membership
from waas.modules.projects.models import Project
from waas.modules.wallets.models import Wallet

from .. import services
from ..models import (
    PolicyRuleSet,
    ScopedHalt,
    TreasuryBatch,
    WithdrawalPolicy,
    WithdrawalRequest,
)

router = Router(tags=["operations"], auth=AnyAuth())
dashboard_router = Router(tags=["operations-dashboard"], auth=DashboardAuth())


class WithdrawalCreateIn(Schema):
    wallet_id: str
    network: str
    asset_id: str
    destination_address: str
    amount: str  # integer base units, as a string
    external_reference: str = ""
    project_id: str = ""  # dashboard callers only; ignored for machine keys


class ApprovalIn(Schema):
    note: str = ""


class RefundIn(Schema):
    amount: str
    reason: str


class PolicyIn(Schema):
    asset_id: str | None = None
    min_single_amount: str | None = None
    max_single_amount: str | None = None
    daily_limit: str | None = None
    approvals_required: int = 1
    auto_approve_below: str = "0"
    service_fee_flat: str = "0"


def _serialize(request_obj: WithdrawalRequest) -> dict:
    return {
        "id": str(request_obj.id),
        "wallet_id": str(request_obj.wallet_id),
        # The customer UID that owns the source wallet (the UID on
        # the customer's own platform), so a withdrawal — and via
        # chain_tx_hash, its transaction — is traceable to a user.
        "external_customer_id": request_obj.wallet.external_customer_id,
        "network": request_obj.network.slug,
        "asset": request_obj.asset.symbol,
        "destination_address": request_obj.destination_address,
        "amount": str(int(request_obj.amount)),
        "status": request_obj.status,
        "status_reason": request_obj.status_reason,
        "external_reference": request_obj.external_reference,
        "approvals_required": request_obj.approvals_required,
        "approvals_received": request_obj.approvals.filter(decision="approved").count(),
        "service_fee": str(int(request_obj.service_fee)),
        "actual_fee": (
            str(int(request_obj.actual_fee)) if request_obj.actual_fee is not None else None
        ),
        "fee_asset": request_obj.fee_asset.symbol if request_obj.fee_asset else None,
        "chain_tx_hash": request_obj.chain_tx_hash,
        "refunded_amount": str(int(request_obj.refunded_amount)),
        "created_at": request_obj.created_at.isoformat(),
        # Phase 17 approval-console visibility: exact asset identity
        # (never symbol alone), the policy decision/trace that
        # admitted the request, fee ceiling, expiry, and bound-intent
        # presence. Approval-bundle signatures are never exposed.
        "asset_id": str(request_obj.asset_id),
        "asset_identity": (
            f"{request_obj.network.slug}:"
            f"{request_obj.asset.contract_or_mint_address or 'native'}"
        ),
        "policy_version": request_obj.policy_version,
        "policy_decision": request_obj.policy_decision,
        "fee_max_amount": (
            str(int(request_obj.fee_max_amount))
            if request_obj.fee_max_amount is not None else None
        ),
        "approvals_expires_at": (
            request_obj.approvals_expires_at.isoformat()
            if request_obj.approvals_expires_at else None
        ),
        "bound_intent_hash": request_obj.bound_intent_hash,
        "bound_intent": request_obj.bound_intent,
        "approval_bundle_count": len(request_obj.approval_bundle or []),
        "requested_by_type": request_obj.requested_by_type,
        "requested_by_id": request_obj.requested_by_id,
        "batch_id": str(request_obj.batch_id) if request_obj.batch_id else None,
        "dispatch_attempts": request_obj.dispatch_attempts,
        "last_error_class": request_obj.last_error_class,
        "approvals": [
            {
                "approver_id": str(a.approver_id),
                "decision": a.decision,
                "note": a.note,
                "intent_fingerprint": a.intent_fingerprint,
                "created_at": a.created_at.isoformat(),
            }
            for a in request_obj.approvals.all().order_by("created_at")
        ],
    }


def _parse_amount(raw: str) -> int:
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise HttpError(422, "amount must be an integer string in base units") from None
    if value <= 0:
        raise HttpError(422, "amount must be positive")
    return value


def _membership_role(request, project: Project):
    membership = Membership.objects.filter(
        organization=project.organization, user=request.actor
    ).first()
    return membership.role if membership else None


@router.post("/withdrawals", response={201: dict, 404: dict, 422: dict, 403: dict})
def create_withdrawal(request, payload: WithdrawalCreateIn):
    wallet = Wallet.objects.filter(id=payload.wallet_id).select_related("project").first()
    if wallet is None:
        raise HttpError(404, "wallet not found")
    if is_machine(request):
        api_key = request.api_key
        if str(api_key.project_id) != str(wallet.project_id):
            raise HttpError(404, "wallet not found")
        if not has_any_scope(request, "withdrawals:write"):
            raise HttpError(403, "missing scope: withdrawals:write")
        actor_type, actor_id = "api", str(api_key.id)
    else:
        resolve_project(request, str(wallet.project_id))
        role = _membership_role(request, wallet.project)
        if role not in services.REQUESTER_ROLES:
            raise HttpError(403, "your role cannot request withdrawals")
        actor_type, actor_id = "dashboard", str(request.actor.id)
    network = BlockchainNetwork.objects.filter(slug=payload.network).first()
    asset = Asset.objects.filter(id=payload.asset_id).first()
    if network is None or asset is None:
        raise HttpError(422, "unknown network or asset")
    idempotency_key = request.headers.get("Idempotency-Key", "")
    if not idempotency_key:
        raise HttpError(422, "Idempotency-Key header is required")
    try:
        created = services.create_withdrawal_request(
            wallet=wallet,
            network=network,
            asset=asset,
            destination_address=payload.destination_address,
            amount=_parse_amount(payload.amount),
            idempotency_key=idempotency_key,
            external_reference=payload.external_reference,
            requested_by_type=actor_type,
            requested_by_id=actor_id,
        )
    except services.IdempotencyConflictError as exc:
        raise HttpError(409, str(exc)) from exc
    except services.OperationsError as exc:
        raise HttpError(422, str(exc)) from exc
    return 201, _serialize(created)


@router.get("/withdrawals", response={200: list[dict], 403: dict, 404: dict})
def list_withdrawals(request, project_id: str = "", status: str = ""):
    if is_machine(request):
        if not has_any_scope(request, "withdrawals:read", "transactions:read", "read"):
            raise HttpError(403, "missing scope: withdrawals:read")
        project_ids = [request.api_key.project_id]
    else:
        project = resolve_project(request, project_id or None)
        project_ids = [project.id]
    queryset = WithdrawalRequest.objects.filter(project_id__in=project_ids).select_related(
        "network", "asset", "fee_asset"
    )
    if status:
        queryset = queryset.filter(status=status)
    return [_serialize(item) for item in queryset.order_by("-created_at")[:200]]


@router.get("/withdrawals/{request_id}", response={200: dict, 404: dict})
def get_withdrawal(request, request_id: str):
    item = (
        WithdrawalRequest.objects.filter(id=request_id)
        .select_related("network", "asset", "fee_asset")
        .first()
    )
    if item is None:
        raise HttpError(404, "withdrawal not found")
    if is_machine(request):
        if str(request.api_key.project_id) != str(item.project_id):
            raise HttpError(404, "withdrawal not found")
    else:
        resolve_project(request, str(item.project_id))
    return _serialize(item)


@dashboard_router.post(
    "/withdrawals/{request_id}/approve", response={200: dict, 403: dict, 404: dict, 422: dict}
)
def approve_withdrawal(request, request_id: str, payload: ApprovalIn):
    return _decide(request, request_id, "approved", payload.note)


@dashboard_router.post(
    "/withdrawals/{request_id}/reject", response={200: dict, 403: dict, 404: dict, 422: dict}
)
def reject_withdrawal(request, request_id: str, payload: ApprovalIn):
    return _decide(request, request_id, "rejected", payload.note)


def _decide(request, request_id: str, decision: str, note: str):
    item = WithdrawalRequest.objects.filter(id=request_id).first()
    if item is None:
        raise HttpError(404, "withdrawal not found")
    resolve_project(request, str(item.project_id))
    try:
        updated = services.record_approval(
            request=item, approver=request.actor, decision=decision, note=note
        )
    except services.OperationsError as exc:
        raise HttpError(422, str(exc)) from exc
    return _serialize(updated)


@dashboard_router.post(
    "/withdrawals/{request_id}/refund", response={200: dict, 403: dict, 404: dict, 422: dict}
)
def refund_withdrawal(request, request_id: str, payload: RefundIn):
    item = WithdrawalRequest.objects.filter(id=request_id).first()
    if item is None:
        raise HttpError(404, "withdrawal not found")
    resolve_project(request, str(item.project_id))
    role = _membership_role(request, item.project)
    if role not in (Membership.Role.OWNER, Membership.Role.ADMINISTRATOR):
        raise HttpError(403, "refunds require an owner or administrator")
    try:
        updated = services.record_refund(
            request=item,
            amount=_parse_amount(payload.amount),
            actor=request.actor,
            reason=payload.reason,
        )
    except services.OperationsError as exc:
        raise HttpError(422, str(exc)) from exc
    return _serialize(updated)


@dashboard_router.get(
    "/projects/{project_id}/withdrawal-policy", response={200: dict, 404: dict}
)
def get_policy(request, project_id: str, asset_id: str | None = None):
    project = resolve_project(request, project_id)
    asset = Asset.objects.filter(id=asset_id).first() if asset_id else None
    policy = services.resolve_policy(project=project, asset=asset) if asset else (
        WithdrawalPolicy.objects.filter(project=project, asset__isnull=True).first()
        or WithdrawalPolicy(project=project)
    )
    return {
        "approvals_required": policy.approvals_required,
        "min_single_amount": (
            str(int(policy.min_single_amount)) if policy.min_single_amount is not None else None
        ),
        "max_single_amount": (
            str(int(policy.max_single_amount)) if policy.max_single_amount is not None else None
        ),
        "daily_limit": str(int(policy.daily_limit)) if policy.daily_limit is not None else None,
        "auto_approve_below": str(int(policy.auto_approve_below)),
        "service_fee_flat": str(int(policy.service_fee_flat)),
    }


@dashboard_router.put(
    "/projects/{project_id}/withdrawal-policy", response={200: dict, 403: dict, 404: dict}
)
def put_policy(request, project_id: str, payload: PolicyIn):
    project = resolve_project(request, project_id)
    role = _membership_role(request, project)
    if role not in (
        Membership.Role.OWNER,
        Membership.Role.ADMINISTRATOR,
        Membership.Role.FINANCE_OPERATOR,
    ):
        raise HttpError(403, "your role cannot edit withdrawal policy")
    asset = Asset.objects.filter(id=payload.asset_id).first() if payload.asset_id else None
    policy, _ = WithdrawalPolicy.objects.update_or_create(
        project=project,
        asset=asset,
        defaults={
            "min_single_amount": (
                int(payload.min_single_amount) if payload.min_single_amount else None
            ),
            "max_single_amount": (
                int(payload.max_single_amount) if payload.max_single_amount else None
            ),
            "daily_limit": int(payload.daily_limit) if payload.daily_limit else None,
            "approvals_required": payload.approvals_required,
            "auto_approve_below": int(payload.auto_approve_below or 0),
            "service_fee_flat": int(payload.service_fee_flat or 0),
        },
    )
    return {
        "approvals_required": policy.approvals_required,
        "min_single_amount": (
            str(int(policy.min_single_amount)) if policy.min_single_amount is not None else None
        ),
        "max_single_amount": (
            str(int(policy.max_single_amount)) if policy.max_single_amount is not None else None
        ),
        "daily_limit": str(int(policy.daily_limit)) if policy.daily_limit is not None else None,
        "auto_approve_below": str(int(policy.auto_approve_below)),
        "service_fee_flat": str(int(policy.service_fee_flat)),
    }


@dashboard_router.get("/projects/{project_id}/finance/journal-export")
def journal_export(request, project_id: str, days: int = 30):
    project = resolve_project(request, project_id)
    role = _membership_role(request, project)
    if role not in (
        Membership.Role.OWNER,
        Membership.Role.ADMINISTRATOR,
        Membership.Role.FINANCE_OPERATOR,
    ):
        raise HttpError(403, "your role cannot export finance data")
    content = services.export_journal_csv(project=project, days=days)
    response = HttpResponse(content, content_type="text/csv")
    response["Content-Disposition"] = (
        f'attachment; filename="journal-{project_id}.csv"'
    )
    return response


# ------------------------------------------------------- operator controls
operator_router = Router(tags=["operator"], auth=DashboardAuth())


class HaltIn(Schema):
    active: bool
    reason: str = ""


@operator_router.get("/operator/platform-halt", response={200: dict, 403: dict})
def get_platform_halt(request):
    if not getattr(request.actor, "is_staff", False):
        raise HttpError(403, "platform halt is an operator control")
    from waas.modules.operations.models import PlatformHalt

    row = PlatformHalt.objects.filter(pk=1).first()
    return {
        "active": bool(row and row.active),
        "reason": row.reason if row else "",
        "updated_at": row.updated_at.isoformat() if row else None,
    }


@operator_router.post("/operator/platform-halt", response={200: dict, 403: dict})
def set_platform_halt(request, payload: HaltIn):
    """Phase 12 kill switch: staff-only, reason required to
    activate, every change audited."""
    if not getattr(request.actor, "is_staff", False):
        raise HttpError(403, "platform halt is an operator control")
    if payload.active and not payload.reason.strip():
        raise HttpError(422, "a reason is required to activate the platform halt")
    from waas.modules.operations.models import PlatformHalt

    row, _ = PlatformHalt.objects.get_or_create(pk=1)
    row.active = payload.active
    row.reason = payload.reason.strip()[:500]
    row.save(update_fields=["active", "reason", "updated_at"])
    AuditEvent.record(
        "operator.platform_halt_changed",
        actor_user=request.actor,
        metadata={"active": payload.active, "reason": row.reason},
    )
    return {"active": row.active, "reason": row.reason}


# ------------------------------------------- Phase 15 policy engine API


class RuleSetIn(Schema):
    scope: str  # platform|organization|project|wallet|network|asset
    rules: list[dict]
    wallet_id: str = ""
    network: str = ""
    asset_id: str = ""


class SimulateIn(Schema):
    wallet_id: str
    network: str
    asset_id: str
    amount: str
    destination_class: str = "external"


class HaltIn2(Schema):
    scope: str
    scope_id: str = ""
    reason: str


class BatchIn(Schema):
    withdrawal_ids: list[str]
    label: str = ""


class IntentBundleIn(Schema):
    intent: dict
    approval_bundle: list[dict]


def _require_step_up(request) -> None:
    """Fresh step-up authentication for sensitive policy/halt
    changes (Phase 15), mirroring the identity module check."""
    import hashlib
    from datetime import timedelta

    from django.conf import settings
    from django.utils import timezone

    from waas.modules.identity.models import DashboardToken

    raw = getattr(request, "dashboard_token", None)
    token = None
    if raw:
        token = DashboardToken.objects.filter(
            token_hash=hashlib.sha256(raw.encode()).hexdigest()
        ).first()
    max_age = int(getattr(settings, "STEP_UP_MAX_AGE_SECONDS", 600))
    if (
        token is None
        or token.step_up_at is None
        or token.step_up_at < timezone.now() - timedelta(seconds=max_age)
    ):
        raise HttpError(403, "Step-up authentication required for this action")


def _serialize_rule_set(rule_set: PolicyRuleSet) -> dict:
    return {
        "id": str(rule_set.id),
        "scope": rule_set.scope_label,
        "version": rule_set.version,
        "version_label": rule_set.version_label,
        "status": rule_set.status,
        "rules": rule_set.rules,
        "created_by": str(rule_set.created_by_id),
        "activated_by": (
            str(rule_set.activated_by_id) if rule_set.activated_by_id else None
        ),
    }


def _rule_set_visible(rule_set: PolicyRuleSet, project: Project) -> bool:
    """A rule set is reachable from a project console only if it is
    platform/network/asset scoped (operator-owned, shown for
    transparency) or belongs to this project's org/project/wallets."""
    if rule_set.is_platform or rule_set.network_id or rule_set.asset_id:
        return True
    if rule_set.organization_id == project.organization_id:
        return True
    if rule_set.project_id == project.id:
        return True
    return bool(
        rule_set.wallet_id
        and Wallet.objects.filter(id=rule_set.wallet_id, project=project).exists()
    )


@dashboard_router.get(
    "/projects/{project_id}/policy-rule-sets", response={200: list[dict], 404: dict}
)
def list_rule_sets(request, project_id: str):
    project = resolve_project(request, project_id)
    from django.db.models import Q

    rule_sets = PolicyRuleSet.objects.filter(
        Q(is_platform=True)
        | Q(organization_id=project.organization_id)
        | Q(project_id=project.id)
        | Q(wallet__project_id=project.id)
        | Q(network__isnull=False)
        | Q(asset__isnull=False)
    ).order_by("-created_at")[:100]
    return [_serialize_rule_set(rs) for rs in rule_sets]


@dashboard_router.post(
    "/projects/{project_id}/policy-rule-sets",
    response={201: dict, 403: dict, 404: dict, 422: dict},
)
def create_rule_set(request, project_id: str, payload: RuleSetIn):
    project = resolve_project(request, project_id)
    role = _membership_role(request, project)
    if payload.scope in ("platform", "network", "asset"):
        # These scopes bind every tenant; only platform operators
        # may create them (Phase 17 authorization tightening).
        if not getattr(request.actor, "is_staff", False):
            raise HttpError(403, "this rule-set scope is an operator control")
    elif role not in (Membership.Role.OWNER, Membership.Role.ADMINISTRATOR):
        raise HttpError(403, "your role cannot create policy rule sets")
    _require_step_up(request)
    wallet = (
        Wallet.objects.filter(id=payload.wallet_id, project=project).first()
        if payload.wallet_id else None
    )
    network = (
        BlockchainNetwork.objects.filter(slug=payload.network).first()
        if payload.network else None
    )
    asset = Asset.objects.filter(id=payload.asset_id).first() if payload.asset_id else None
    try:
        rule_set = services.create_policy_rule_set(
            scope=payload.scope, rules=payload.rules, created_by=request.actor,
            organization=project.organization, project=project,
            wallet=wallet, network=network, asset=asset,
        )
    except Exception as exc:
        raise HttpError(422, str(exc)) from exc
    return 201, _serialize_rule_set(rule_set)


@dashboard_router.post(
    "/projects/{project_id}/policy-rule-sets/{rule_set_id}/activate",
    response={200: dict, 403: dict, 404: dict, 422: dict},
)
def activate_rule_set(request, project_id: str, rule_set_id: str):
    project = resolve_project(request, project_id)
    role = _membership_role(request, project)
    if role not in (Membership.Role.OWNER, Membership.Role.ADMINISTRATOR) and not getattr(
        request.actor, "is_staff", False
    ):
        raise HttpError(403, "your role cannot activate policy rule sets")
    _require_step_up(request)
    rule_set = PolicyRuleSet.objects.filter(id=rule_set_id).first()
    if rule_set is None or not _rule_set_visible(rule_set, project):
        raise HttpError(404, "rule set not found")
    if (
        rule_set.is_platform or rule_set.network_id or rule_set.asset_id
    ) and not getattr(request.actor, "is_staff", False):
        raise HttpError(403, "this rule-set scope is an operator control")
    try:
        updated = services.activate_policy_rule_set(
            rule_set=rule_set, actor=request.actor
        )
    except services.OperationsError as exc:
        raise HttpError(422, str(exc)) from exc
    return _serialize_rule_set(updated)


@dashboard_router.post(
    "/projects/{project_id}/policy-simulate",
    response={200: dict, 404: dict, 422: dict},
)
def simulate_policy(request, project_id: str, payload: SimulateIn):
    project = resolve_project(request, project_id)
    wallet = Wallet.objects.filter(id=payload.wallet_id, project=project).first()
    network = BlockchainNetwork.objects.filter(slug=payload.network).first()
    asset = Asset.objects.filter(id=payload.asset_id).first()
    if wallet is None or network is None or asset is None:
        raise HttpError(422, "unknown wallet, network or asset")
    return services.simulate_policy(
        project=project, wallet=wallet, network=network, asset=asset,
        amount=_parse_amount(payload.amount),
        destination_class=payload.destination_class,
    )


@dashboard_router.post(
    "/projects/{project_id}/scoped-halts",
    response={201: dict, 403: dict, 404: dict, 422: dict},
)
def create_scoped_halt(request, project_id: str, payload: HaltIn2):
    project = resolve_project(request, project_id)
    role = _membership_role(request, project)
    if payload.scope in ("platform", "organization", "network") and not getattr(
        request.actor, "is_staff", False
    ):
        raise HttpError(403, "this halt scope is an operator control")
    if role not in (Membership.Role.OWNER, Membership.Role.ADMINISTRATOR) and not getattr(
        request.actor, "is_staff", False
    ):
        raise HttpError(403, "your role cannot raise halts")
    _require_step_up(request)
    scope_id = payload.scope_id
    if payload.scope == "project":
        scope_id = str(project.id)
    elif payload.scope == "organization":
        scope_id = str(project.organization_id)
    elif payload.scope == "wallet":
        if not Wallet.objects.filter(id=scope_id, project=project).exists():
            raise HttpError(422, "wallet halt requires a wallet in this project")
    elif payload.scope == "network":
        network = BlockchainNetwork.objects.filter(slug=scope_id).first() or (
            BlockchainNetwork.objects.filter(id=scope_id).first()
            if scope_id.isdigit() else None
        )
        if network is None:
            raise HttpError(422, "unknown network")
        scope_id = str(network.id)
    try:
        halt = services.create_scoped_halt(
            scope=payload.scope, scope_id=scope_id,
            reason=payload.reason, actor=request.actor,
        )
    except services.OperationsError as exc:
        raise HttpError(422, str(exc)) from exc
    return 201, {"id": str(halt.id), "scope": halt.scope,
                 "scope_id": halt.scope_id, "active": halt.active}


@dashboard_router.post(
    "/scoped-halts/{halt_id}/release",
    response={200: dict, 403: dict, 404: dict, 422: dict},
)
def release_scoped_halt(request, halt_id: str, payload: HaltIn):
    _require_step_up(request)
    halt = ScopedHalt.objects.filter(id=halt_id).first()
    if halt is None:
        raise HttpError(404, "halt not found")
    _authorize_halt_release(request, halt)
    try:
        updated = services.release_scoped_halt(
            halt=halt, reason=payload.reason, actor=request.actor
        )
    except services.OperationsError as exc:
        raise HttpError(422, str(exc)) from exc
    return {"id": str(updated.id), "active": updated.active}


@dashboard_router.post(
    "/projects/{project_id}/treasury-batches",
    response={201: dict, 403: dict, 404: dict, 422: dict},
)
def create_batch(request, project_id: str, payload: BatchIn):
    project = resolve_project(request, project_id)
    role = _membership_role(request, project)
    if role not in (
        Membership.Role.OWNER, Membership.Role.ADMINISTRATOR,
        Membership.Role.FINANCE_OPERATOR,
    ):
        raise HttpError(403, "your role cannot create treasury batches")
    try:
        batch = services.create_treasury_batch(
            project=project, withdrawal_ids=payload.withdrawal_ids,
            label=payload.label, actor=request.actor,
        )
    except services.OperationsError as exc:
        raise HttpError(422, str(exc)) from exc
    return 201, {"id": str(batch.id), "status": batch.status,
                 "members": batch.withdrawals.count()}


@dashboard_router.post(
    "/withdrawals/{request_id}/intent-bundle",
    response={200: dict, 403: dict, 404: dict, 422: dict},
)
def attach_intent_bundle(request, request_id: str, payload: IntentBundleIn):
    """Attach the Phase 14 bound intent + opaque approval bundle
    produced by the independent approval domain. Django stores
    and forwards it; it cannot create approvals."""
    item = WithdrawalRequest.objects.filter(id=request_id).first()
    if item is None:
        raise HttpError(404, "withdrawal not found")
    resolve_project(request, str(item.project_id))
    role = _membership_role(request, item.project)
    if role not in (Membership.Role.OWNER, Membership.Role.ADMINISTRATOR):
        raise HttpError(403, "your role cannot attach intent bundles")
    _require_step_up(request)
    try:
        updated = services.persist_bound_intent(
            request=item, intent=payload.intent,
            approval_bundle=payload.approval_bundle,
        )
    except services.OperationsError as exc:
        raise HttpError(422, str(exc)) from exc
    return {"id": str(updated.id), "bound_intent_hash": updated.bound_intent_hash}


# ------------------------------------------- Phase 17 console endpoints


def _authorize_halt_release(request, halt: ScopedHalt) -> None:
    """Platform/organization/network halts are operator controls;
    project/wallet halts need owner/administrator of that tenant.
    Cross-tenant halts are indistinguishable from missing (404)."""
    if halt.scope in ("platform", "organization", "network"):
        if not getattr(request.actor, "is_staff", False):
            raise HttpError(403, "this halt scope is an operator control")
        return
    if halt.scope == "project":
        project = Project.objects.filter(id=halt.scope_id).first()
    else:  # wallet
        wallet = Wallet.objects.filter(id=halt.scope_id).select_related("project").first()
        project = wallet.project if wallet else None
    if project is None:
        raise HttpError(404, "halt not found")
    role = _membership_role(request, project)
    if role is None and not getattr(request.actor, "is_staff", False):
        raise HttpError(404, "halt not found")
    if role not in (Membership.Role.OWNER, Membership.Role.ADMINISTRATOR) and not getattr(
        request.actor, "is_staff", False
    ):
        raise HttpError(403, "your role cannot release halts")


def _serialize_halt(halt: ScopedHalt) -> dict:
    return {
        "id": str(halt.id),
        "scope": halt.scope,
        "scope_id": halt.scope_id,
        "active": halt.active,
        "reason": halt.reason,
        "created_by": str(halt.created_by_id),
        "released_by": str(halt.released_by_id) if halt.released_by_id else None,
        "release_reason": halt.release_reason,
        "created_at": halt.created_at.isoformat(),
        "released_at": halt.released_at.isoformat() if halt.released_at else None,
    }


@dashboard_router.get(
    "/projects/{project_id}/scoped-halts", response={200: list[dict], 404: dict}
)
def list_scoped_halts(request, project_id: str):
    """Halts that can affect this project: platform, its org,
    the project itself, any network, and its wallets."""
    project = resolve_project(request, project_id)
    from django.db.models import Q

    wallet_ids = [str(w) for w in Wallet.objects.filter(project=project).values_list("id", flat=True)]
    halts = ScopedHalt.objects.filter(
        Q(scope="platform")
        | Q(scope="organization", scope_id=str(project.organization_id))
        | Q(scope="project", scope_id=str(project.id))
        | Q(scope="network")
        | Q(scope="wallet", scope_id__in=wallet_ids)
    ).order_by("-created_at")[:100]
    return [_serialize_halt(h) for h in halts]


@dashboard_router.post(
    "/projects/{project_id}/policy-rule-sets/{rule_set_id}/rollback",
    response={201: dict, 403: dict, 404: dict, 422: dict},
)
def rollback_rule_set(request, project_id: str, rule_set_id: str):
    """Copy an old version into a new draft (dual activation still
    required); history is never rewritten."""
    project = resolve_project(request, project_id)
    role = _membership_role(request, project)
    if role not in (Membership.Role.OWNER, Membership.Role.ADMINISTRATOR) and not getattr(
        request.actor, "is_staff", False
    ):
        raise HttpError(403, "your role cannot roll back policy rule sets")
    _require_step_up(request)
    rule_set = PolicyRuleSet.objects.filter(id=rule_set_id).first()
    if rule_set is None or not _rule_set_visible(rule_set, project):
        raise HttpError(404, "rule set not found")
    if (
        rule_set.is_platform or rule_set.network_id or rule_set.asset_id
    ) and not getattr(request.actor, "is_staff", False):
        raise HttpError(403, "this rule-set scope is an operator control")
    draft = services.rollback_policy_rule_set(rule_set=rule_set, actor=request.actor)
    return 201, _serialize_rule_set(draft)


def _serialize_batch(batch: TreasuryBatch) -> dict:
    return {
        "id": str(batch.id),
        "project_id": str(batch.project_id),
        "label": batch.label,
        "status": batch.status,
        "created_by": str(batch.created_by_id),
        "approved_by": str(batch.approved_by_id) if batch.approved_by_id else None,
        "created_at": batch.created_at.isoformat(),
        "members": [
            _serialize(member)
            for member in batch.withdrawals.select_related(
                "network", "asset", "fee_asset", "wallet"
            ).order_by("created_at")
        ],
    }


@dashboard_router.get(
    "/projects/{project_id}/treasury-batches", response={200: list[dict], 404: dict}
)
def list_treasury_batches(request, project_id: str):
    project = resolve_project(request, project_id)
    batches = (
        TreasuryBatch.objects.filter(project=project)
        .prefetch_related("withdrawals")
        .order_by("-created_at")[:100]
    )
    return [_serialize_batch(b) for b in batches]


@dashboard_router.post(
    "/projects/{project_id}/treasury-batches/{batch_id}/approve",
    response={200: dict, 403: dict, 404: dict, 422: dict},
)
def approve_treasury_batch(request, project_id: str, batch_id: str):
    """Dual approval: the batch creator cannot approve it
    (enforced in the service); step-up required."""
    project = resolve_project(request, project_id)
    role = _membership_role(request, project)
    if role not in (
        Membership.Role.OWNER, Membership.Role.ADMINISTRATOR,
        Membership.Role.FINANCE_OPERATOR,
    ):
        raise HttpError(403, "your role cannot approve treasury batches")
    _require_step_up(request)
    batch = TreasuryBatch.objects.filter(id=batch_id, project=project).first()
    if batch is None:
        raise HttpError(404, "batch not found")
    try:
        updated = services.approve_treasury_batch(batch=batch, actor=request.actor)
    except services.OperationsError as exc:
        raise HttpError(422, str(exc)) from exc
    return _serialize_batch(updated)


@dashboard_router.get(
    "/projects/{project_id}/reconciliation",
    response={200: dict, 403: dict, 404: dict, 422: dict},
)
def reconciliation(request, project_id: str, wallet_id: str = "", network: str = ""):
    """Per-wallet/network/asset reconciliation for the console.
    The network-wide report aggregates pooled custody across
    tenants, so it is staff-only; tenants get their wallet report."""
    project = resolve_project(request, project_id)
    net = BlockchainNetwork.objects.filter(slug=network).first()
    if net is None:
        raise HttpError(422, "unknown network")
    from waas.modules.indexing import services as indexing_services

    if wallet_id:
        wallet = Wallet.objects.filter(id=wallet_id, project=project).first()
        if wallet is None:
            raise HttpError(404, "wallet not found")
        return indexing_services.wallet_reconciliation_report(wallet=wallet, network=net)
    if not getattr(request.actor, "is_staff", False):
        raise HttpError(403, "network-wide reconciliation is an operator view")
    return indexing_services.reconciliation_report(network=net)
