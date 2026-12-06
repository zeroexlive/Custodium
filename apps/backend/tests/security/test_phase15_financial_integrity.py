"""Phase 15: financial integrity + policy engine regression tests.

Concurrency tests run on real PostgreSQL only (SQLite in-memory
cannot exercise row locks across connections); they are skipped
— not passed — on SQLite.
"""
from __future__ import annotations

import threading
from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection, connections
from django.utils import timezone

from waas.modules.assets.models import Asset
from waas.modules.ledger import services as ledger_services
from waas.modules.ledger.models import AccountType, JournalEntry
from waas.modules.networks.models import BlockchainNetwork
from waas.modules.operations import policy as policy_engine
from waas.modules.operations import services
from waas.modules.operations.models import (
    ConsolidationSchedule,
    OutboxEvent,
    PolicyRuleSet,
    ScopedHalt,
    WithdrawalPolicy,
    WithdrawalRequest,
)
from waas.modules.organizations.models import Membership, Organization
from waas.modules.projects.models import Project
from waas.modules.wallets.models import Wallet

DEST = "0x3535353535353535353535353535353535353535"
DEST2 = "0x4545454545454545454545454545454545454545"


@pytest.fixture()
def ctx(db):
    call_command("seed_networks_assets")
    User = get_user_model()
    org = Organization.objects.create(name="P15 Org", slug="p15-org")
    owner = User.objects.create_user(email="p15-owner@example.com", password="x" * 12)
    approver = User.objects.create_user(email="p15-appr@example.com", password="x" * 12)
    approver2 = User.objects.create_user(email="p15-appr2@example.com", password="x" * 12)
    for user, role in (
        (owner, Membership.Role.OWNER),
        (approver, Membership.Role.WITHDRAWAL_APPROVER),
        (approver2, Membership.Role.WITHDRAWAL_APPROVER),
    ):
        Membership.objects.create(organization=org, user=user, role=role)
    project = Project.objects.create(
        organization=org, name="Main", environment="sandbox", created_by=owner
    )
    network = BlockchainNetwork.objects.get(slug="ethereum")
    asset = Asset.objects.get(network=network, symbol="USDT")
    wallet = Wallet.objects.create(
        project=project, label="p15", external_customer_id="cust_1"
    )
    from waas.modules.wallets import services as wallet_services

    wallet_services.record_derived_address(
        wallet=wallet, network=network,
        address="0x1111111111111111111111111111111111111111",
        derivation_path="custodium/evm/1",
    )
    ledger_services.post_journal(
        project=project, asset=asset,
        entry_type=JournalEntry.EntryType.DEPOSIT_CREDIT,
        lines=[
            {"account": ledger_services.get_or_create_account(
                project=project, asset=asset,
                account_type=AccountType.CUSTODY_ONCHAIN),
             "side": "debit", "amount": 10_000_000},
            {"account": ledger_services.get_or_create_account(
                project=project, asset=asset,
                account_type=AccountType.CUSTOMER_AVAILABLE, external_ref="cust_1"),
             "side": "credit", "amount": 10_000_000},
        ],
        idempotency_key="seed:p15", operation_type="deposit", operation_id="seed",
    )
    return {
        "org": org, "project": project, "network": network, "asset": asset,
        "wallet": wallet, "owner": owner, "approver": approver,
        "approver2": approver2,
    }


def create(ctx, amount=1000, key="k1", dest=DEST):
    return services.create_withdrawal_request(
        wallet=ctx["wallet"], network=ctx["network"], asset=ctx["asset"],
        destination_address=dest, amount=amount, idempotency_key=key,
    )


# ---------------------------------------------------------- A08 / A03


@pytest.mark.django_db
def test_idempotency_replay_same_intent_and_conflict_on_change(ctx):
    first = create(ctx)
    replay = create(ctx)
    assert replay.id == first.id
    with pytest.raises(services.IdempotencyConflictError):
        create(ctx, amount=2000)
    with pytest.raises(services.IdempotencyConflictError):
        create(ctx, dest=DEST2)
    assert WithdrawalRequest.objects.count() == 1


@pytest.mark.django_db
def test_policy_engine_deny_precedence_velocity_and_fail_closed():
    rules = policy_engine.validate_rules([
        {"id": "auto-small", "action": "auto_approve", "max_amount": "100"},
        {"id": "quorum-large", "action": "approval_quorum",
         "approvals_required": 2, "min_amount": "101"},
        {"id": "velocity", "action": "deny",
         "velocity": {"window": "rolling_24h", "limit": "1000"}},
    ])
    ctxv = policy_engine.PolicyContext(
        operation="withdrawal", amount=50, velocity_totals={"rolling_24h": 0}
    )
    assert policy_engine.evaluate([("project", rules)], ctxv).action == "auto_approve"
    ctxv.amount = 500
    decision = policy_engine.evaluate([("project", rules)], ctxv)
    assert decision.action == "approval_quorum" and decision.approvals_required == 2
    ctxv.velocity_totals = {"rolling_24h": 600}
    decision = policy_engine.evaluate([("project", rules)], ctxv)
    assert decision.action == "deny"  # deny beats quorum
    assert any(t["rule_id"] == "velocity" and t["matched"] for t in decision.trace)
    # No matching rule -> fail closed.
    only_auto = policy_engine.validate_rules(
        [{"id": "a", "action": "auto_approve", "max_amount": "10"}]
    )
    ctxv.amount = 999
    ctxv.velocity_totals = {}
    assert policy_engine.evaluate([("project", only_auto)], ctxv).action == "deny"
    with pytest.raises(policy_engine.PolicyRuleError):
        policy_engine.validate_rules([{"id": "x", "action": "maybe"}])
    with pytest.raises(policy_engine.PolicyRuleError):
        policy_engine.validate_rules(
            [{"id": "x", "action": "deny", "min_amount": "1.5"}]
        )


@pytest.mark.django_db
def test_rule_set_dual_activation_supersede_and_rollback(ctx):
    draft = services.create_policy_rule_set(
        scope="project", project=ctx["project"], created_by=ctx["owner"],
        rules=[{"id": "q", "action": "approval_quorum", "approvals_required": 2}],
    )
    with pytest.raises(services.OperationsError):
        services.activate_policy_rule_set(rule_set=draft, actor=ctx["owner"])
    services.activate_policy_rule_set(rule_set=draft, actor=ctx["approver"])
    request = create(ctx)
    assert request.approvals_required == 2
    assert "v1" in request.policy_version
    assert request.policy_decision["action"] == "approval_quorum"
    # Platform deny cannot be overridden by tenant auto-approve.
    platform = services.create_policy_rule_set(
        scope="platform", created_by=ctx["owner"],
        rules=[{"id": "cap", "action": "deny", "min_amount": "5000"}],
    )
    services.activate_policy_rule_set(rule_set=platform, actor=ctx["approver"])
    denied = create(ctx, amount=6000, key="k2")
    assert denied.status == WithdrawalRequest.Status.REJECTED
    # Rollback drafts a copy needing its own dual approval.
    rollback = services.rollback_policy_rule_set(rule_set=draft, actor=ctx["owner"])
    assert rollback.status == PolicyRuleSet.Status.DRAFT
    assert rollback.version == 2 and rollback.rules == draft.rules
    simulation = services.simulate_policy(
        project=ctx["project"], wallet=ctx["wallet"], network=ctx["network"],
        asset=ctx["asset"], amount=6000,
    )
    assert simulation["action"] == "deny" and simulation["trace"]


@pytest.mark.django_db
def test_approval_expiry_and_intent_binding(ctx):
    request = create(ctx)
    WithdrawalRequest.objects.filter(pk=request.pk).update(
        approvals_expires_at=timezone.now() - timedelta(minutes=1)
    )
    with pytest.raises(services.OperationsError):
        services.record_approval(
            request=request, approver=ctx["approver"], decision="approved"
        )
    request.refresh_from_db()
    assert request.status == WithdrawalRequest.Status.EXPIRED
    # Mutated intent invalidates approvals.
    request2 = create(ctx, key="k2")
    WithdrawalRequest.objects.filter(pk=request2.pk).update(amount=9999)
    request2.refresh_from_db()
    with pytest.raises(services.OperationsError):
        services.record_approval(
            request=request2, approver=ctx["approver"], decision="approved"
        )


@pytest.mark.django_db
def test_scoped_halt_blocks_and_releases(ctx):
    halt = services.create_scoped_halt(
        scope="wallet", scope_id=str(ctx["wallet"].id),
        reason="investigation", actor=ctx["owner"],
    )
    with pytest.raises(services.OperationsError):
        create(ctx)
    with pytest.raises(services.OperationsError):
        services.create_scoped_halt(
            scope="wallet", scope_id=str(ctx["wallet"].id),
            reason="again", actor=ctx["owner"],
        )
    services.release_scoped_halt(halt=halt, reason="cleared", actor=ctx["approver"])
    assert create(ctx).status == WithdrawalRequest.Status.PENDING_POLICY
    assert ScopedHalt.objects.filter(active=True).count() == 0


@pytest.mark.django_db
def test_dispatch_lease_claim_heartbeat_reclaim(ctx):
    WithdrawalPolicy.objects.create(
        project=ctx["project"], asset=None, approvals_required=0
    )
    request = create(ctx)
    assert request.status == WithdrawalRequest.Status.APPROVED
    claimed = services.claim_dispatch(request=request, worker_id="w1")
    assert claimed.status == WithdrawalRequest.Status.SIGNING
    with pytest.raises(services.OperationsError):
        services.claim_dispatch(request=request, worker_id="w2")
    assert services.heartbeat_dispatch(request=request, worker_id="w1")
    assert not services.heartbeat_dispatch(request=request, worker_id="w2")
    WithdrawalRequest.objects.filter(pk=request.pk).update(
        lease_expires_at=timezone.now() - timedelta(minutes=1)
    )
    reclaimed = services.claim_dispatch(request=request, worker_id="w2")
    assert reclaimed.lease_owner == "w2" and reclaimed.dispatch_attempts == 2


@pytest.mark.django_db
def test_outbox_dedupe_and_delivery(ctx):
    WithdrawalPolicy.objects.create(
        project=ctx["project"], asset=None, approvals_required=0
    )
    request = create(ctx)
    request.status = WithdrawalRequest.Status.FAILED
    event = services._record_outbox(request)
    again = services._record_outbox(request)
    assert event.id == again.id
    assert services.deliver_outbox_event(event, worker_id="w1")
    assert not services.deliver_outbox_event(event, worker_id="w2")
    event.refresh_from_db()
    assert event.status == OutboxEvent.Status.DELIVERED
    assert services.process_outbox() == 0


@pytest.mark.django_db
def test_treasury_batch_and_consolidation_due(ctx):
    WithdrawalPolicy.objects.create(
        project=ctx["project"], asset=None, approvals_required=0
    )
    r1, r2 = create(ctx, key="b1"), create(ctx, key="b2")
    batch = services.create_treasury_batch(
        project=ctx["project"], withdrawal_ids=[r1.id, r2.id],
        label="payouts", actor=ctx["owner"],
    )
    assert batch.withdrawals.count() == 2
    with pytest.raises(services.OperationsError):
        services.approve_treasury_batch(batch=batch, actor=ctx["owner"])
    services.approve_treasury_batch(batch=batch, actor=ctx["approver"])
    schedule = ConsolidationSchedule.objects.create(
        project=ctx["project"], wallet=ctx["wallet"], network=ctx["network"],
        asset=ctx["asset"], threshold_amount=1000, reserve_amount=500,
        created_by=ctx["owner"],
    )
    assert services.consolidation_due(schedule=schedule, balance=1499)["due"] is False
    due = services.consolidation_due(schedule=schedule, balance=1500)
    assert due["due"] is True and due["sweepable_amount"] == "1000"


@pytest.mark.django_db
def test_bound_intent_persist_and_bundle_validation(ctx):
    request = create(ctx)
    intent = services.build_withdrawal_intent(
        request=request, signing_payload_hash="ab" * 32,
        payload_hash="cd" * 32, nonce_or_sequence="7",
    )
    assert intent["amount"] == "1000"
    assert intent["asset_id"].startswith("ethereum:0x")
    assert intent["policy_version"] == "legacy"
    with pytest.raises(services.OperationsError):
        services.persist_bound_intent(
            request=request, intent=intent, approval_bundle=[]
        )
    updated = services.persist_bound_intent(
        request=request, intent=intent,
        approval_bundle=[{"authority_id": "auth-1", "signature": "ff"}],
    )
    assert updated.bound_intent_hash and updated.approval_bundle


@pytest.mark.django_db
def test_ledger_reservation_replay_conflict(ctx):
    kwargs = dict(
        project=ctx["project"], asset=ctx["asset"], external_ref="cust_1",
        amount=100, operation_type="withdrawal", operation_id="op1",
        idempotency_key="res:1",
    )
    reservation, created = ledger_services.reserve_funds(**kwargs)
    assert created
    again, created = ledger_services.reserve_funds(**kwargs)
    assert not created and again.id == reservation.id
    with pytest.raises(ledger_services.IdempotencyConflictError):
        ledger_services.reserve_funds(**{**kwargs, "amount": 200})


@pytest.mark.django_db
def test_wallet_reconciliation_report(ctx):
    from waas.modules.evm.models import EvmTransaction
    from waas.modules.indexing.models import ObservedDeposit
    from waas.modules.indexing.services import wallet_reconciliation_report
    from waas.modules.wallets.models import Address

    address = Address.objects.get(wallet=ctx["wallet"], network=ctx["network"])
    ObservedDeposit.objects.create(
        network=ctx["network"], address=address, wallet=ctx["wallet"],
        asset=ctx["asset"], tx_hash="0x" + "11" * 32, occurrence=0,
        from_address=DEST, amount=10_000_000, block_number=1,
        block_hash="0x" + "22" * 32, status=ObservedDeposit.Status.CREDITED,
    )
    # Reorged-out deposits must not count toward expected custody.
    ObservedDeposit.objects.create(
        network=ctx["network"], address=address, wallet=ctx["wallet"],
        asset=ctx["asset"], tx_hash="0x" + "33" * 32, occurrence=0,
        from_address=DEST, amount=777, block_number=2,
        block_hash="0x" + "44" * 32,
        status=ObservedDeposit.Status.REORGED_OUT,
    )
    report = wallet_reconciliation_report(
        wallet=ctx["wallet"], network=ctx["network"]
    )
    row = next(r for r in report["assets"] if r["asset"] == "USDT")
    assert report["ledger_scope"] == "cust_1"
    assert row["observed_deposits"] == "10000000"
    assert row["ledger_customer_claim"] == "10000000"
    assert row["balanced"] is True
    EvmTransaction.objects.create(
        idempotency_key="recon:wd:1", wallet=ctx["wallet"],
        network=ctx["network"], asset=ctx["asset"],
        from_address=address.address, to_address=DEST, amount=4000,
        status=EvmTransaction.Status.CONFIRMED,
    )
    report = wallet_reconciliation_report(
        wallet=ctx["wallet"], network=ctx["network"]
    )
    row = next(r for r in report["assets"] if r["asset"] == "USDT")
    assert row["settled_withdrawals"] == "4000"
    assert row["difference"] == "4000"
    assert row["balanced"] is False


# ------------------------------------------------- PostgreSQL concurrency

pg_only = pytest.mark.skipif(
    connection.vendor != "postgresql",
    reason="row-lock concurrency requires real PostgreSQL",
)


def _run_threads(fn, count):
    results, errors = [], []

    def worker(index):
        try:
            results.append(fn(index))
        except Exception as exc:  # noqa: BLE001 - collected for assertions
            errors.append(exc)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    return results, errors


@pg_only
@pytest.mark.django_db(transaction=True)
def test_concurrent_daily_limit_never_exceeded(ctx):
    WithdrawalPolicy.objects.create(
        project=ctx["project"], asset=None, approvals_required=0,
        daily_limit=100,
    )
    results, errors = _run_threads(
        lambda i: create(ctx, amount=30, key=f"race-{i}").status, 10
    )
    assert not errors, errors
    accepted = [s for s in results if s != WithdrawalRequest.Status.REJECTED]
    assert len(accepted) == 3  # 3*30 <= 100 < 4*30
    total = sum(
        int(r.amount)
        for r in WithdrawalRequest.objects.exclude(
            status=WithdrawalRequest.Status.REJECTED
        )
    )
    assert total == 90


@pg_only
@pytest.mark.django_db(transaction=True)
def test_concurrent_duplicate_idempotency_one_row(ctx):
    results, errors = _run_threads(lambda i: str(create(ctx, key="dup").id), 8)
    assert not errors, errors
    assert len(set(results)) == 1
    assert WithdrawalRequest.objects.count() == 1


@pg_only
@pytest.mark.django_db(transaction=True)
def test_concurrent_idempotency_conflict(ctx):
    def attempt(i):
        return create(ctx, amount=1000 + i, key="conflict").id

    results, errors = _run_threads(attempt, 6)
    assert len(results) == 1
    assert len(errors) == 5
    assert all(
        isinstance(e, services.IdempotencyConflictError) for e in errors
    ), errors
    assert WithdrawalRequest.objects.count() == 1


@pg_only
@pytest.mark.django_db(transaction=True)
def test_concurrent_approvals_quorum_counted_once(ctx):
    WithdrawalPolicy.objects.create(
        project=ctx["project"], asset=None, approvals_required=2
    )
    request = create(ctx)
    User = get_user_model()
    approvers = []
    for i in range(4):
        user = User.objects.create_user(
            email=f"race-appr{i}@example.com", password="x" * 12
        )
        Membership.objects.create(
            organization=ctx["org"], user=user,
            role=Membership.Role.WITHDRAWAL_APPROVER,
        )
        approvers.append(user)

    def approve(i):
        fresh = WithdrawalRequest.objects.get(pk=request.pk)
        return services.record_approval(
            request=fresh, approver=approvers[i], decision="approved"
        ).status

    results, errors = _run_threads(approve, 4)
    request.refresh_from_db()
    assert request.status == WithdrawalRequest.Status.APPROVED
    assert request.approvals.count() == 2
    assert len(results) == 2 and len(errors) == 2


@pg_only
@pytest.mark.django_db(transaction=True)
def test_concurrent_dispatch_claim_one_winner(ctx):
    WithdrawalPolicy.objects.create(
        project=ctx["project"], asset=None, approvals_required=0
    )
    request = create(ctx)

    def claim(i):
        fresh = WithdrawalRequest.objects.get(pk=request.pk)
        return services.claim_dispatch(request=fresh, worker_id=f"w{i}").lease_owner

    results, errors = _run_threads(claim, 6)
    assert len(results) == 1 and len(errors) == 5


@pg_only
@pytest.mark.django_db(transaction=True)
def test_concurrent_ledger_post_same_key_conflict(ctx):
    def post(i):
        account_a = ledger_services.get_or_create_account(
            project=ctx["project"], asset=ctx["asset"],
            account_type=AccountType.CUSTODY_ONCHAIN,
        )
        account_b = ledger_services.get_or_create_account(
            project=ctx["project"], asset=ctx["asset"],
            account_type=AccountType.CUSTOMER_AVAILABLE, external_ref="cust_1",
        )
        amount = 100 + i
        entry, _ = ledger_services.post_journal(
            project=ctx["project"], asset=ctx["asset"],
            entry_type=JournalEntry.EntryType.ADJUSTMENT,
            lines=[
                {"account": account_a, "side": "debit", "amount": amount},
                {"account": account_b, "side": "credit", "amount": amount},
            ],
            idempotency_key="race:journal", reason="concurrency test",
        )
        return str(entry.id)

    results, errors = _run_threads(post, 6)
    assert len(results) == 1, (results, errors)
    assert all(
        isinstance(e, ledger_services.IdempotencyConflictError) for e in errors
    ), errors
