"""Phase 17: enterprise console APIs, SDK contract, ops endpoints.

Synthetic data only. Covers the dashboard-reachability backends for
Phase 15 controls (policy rule sets, scoped halts, treasury batches,
intent bundles, reconciliation), tenant isolation on those controls,
wallet purpose/group labels, token-gated metrics, an app-level
backup/restore rehearsal, and the OpenAPI contract the SDKs target.
"""
from __future__ import annotations

import hashlib
import io
import json

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import Client, override_settings
from django.utils import timezone

from waas.modules.assets.models import Asset
from waas.modules.identity.models import DashboardToken
from waas.modules.networks.models import BlockchainNetwork
from waas.modules.operations import services
from waas.modules.operations.models import ScopedHalt, TreasuryBatch, WithdrawalRequest
from waas.modules.organizations.models import Membership, Organization
from waas.modules.projects.models import Project
from waas.modules.wallets.models import Wallet


def _headers(user, *, step_up=True):
    token, raw = DashboardToken.issue(user)
    if step_up:
        token.step_up_at = timezone.now()
        token.save(update_fields=["step_up_at"])
    return {"HTTP_AUTHORIZATION": f"Bearer {raw}"}


@pytest.fixture()
def ctx(db):
    call_command("seed_networks_assets")
    User = get_user_model()
    org = Organization.objects.create(name="P17 Org", slug="p17-org")
    other_org = Organization.objects.create(name="Other", slug="p17-other")
    owner = User.objects.create_user(email="p17-owner@example.com", password="x" * 12)
    admin = User.objects.create_user(email="p17-admin@example.com", password="x" * 12)
    outsider = User.objects.create_user(email="p17-out@example.com", password="x" * 12)
    staff = User.objects.create_user(
        email="p17-staff@example.com", password="x" * 12, is_staff=True
    )
    staff.totp_enabled = True
    staff.save(update_fields=["totp_enabled"])
    Membership.objects.create(organization=org, user=owner, role=Membership.Role.OWNER)
    Membership.objects.create(
        organization=org, user=admin, role=Membership.Role.ADMINISTRATOR
    )
    Membership.objects.create(
        organization=other_org, user=outsider, role=Membership.Role.OWNER
    )
    project = Project.objects.create(
        organization=org, name="Main", environment="sandbox", created_by=owner
    )
    network = BlockchainNetwork.objects.get(slug="ethereum")
    asset = Asset.objects.get(network=network, symbol="USDT")
    wallet = Wallet.objects.create(
        project=project, label="treasury-1", external_customer_id="cust_1"
    )
    return {
        "org": org, "project": project, "network": network, "asset": asset,
        "wallet": wallet, "owner": owner, "admin": admin,
        "outsider": outsider, "staff": staff,
    }


def _post(client, path, payload, headers):
    return client.post(
        path, data=json.dumps(payload), content_type="application/json", **headers
    )


@pytest.mark.django_db
def test_scoped_halts_list_create_release_and_tenant_isolation(ctx):
    client = Client()
    pid = ctx["project"].id
    created = _post(
        client, f"/api/v1/projects/{pid}/scoped-halts",
        {"scope": "project", "reason": "incident drill"}, _headers(ctx["owner"]),
    )
    assert created.status_code == 201, created.content
    halt_id = created.json()["id"]

    listed = client.get(
        f"/api/v1/projects/{pid}/scoped-halts", **_headers(ctx["admin"])
    )
    assert listed.status_code == 200, listed.content
    rows = listed.json()
    assert [r["id"] for r in rows] == [halt_id]
    assert rows[0]["reason"] == "incident drill" and rows[0]["active"] is True

    # Outsider cannot list this project's halts nor release the halt.
    assert client.get(
        f"/api/v1/projects/{pid}/scoped-halts", **_headers(ctx["outsider"])
    ).status_code == 404
    denied = _post(
        client, f"/api/v1/scoped-halts/{halt_id}/release",
        {"active": False, "reason": "not mine"}, _headers(ctx["outsider"]),
    )
    assert denied.status_code in (403, 404), denied.content
    assert ScopedHalt.objects.get(id=halt_id).active is True

    released = _post(
        client, f"/api/v1/scoped-halts/{halt_id}/release",
        {"active": False, "reason": "drill complete"}, _headers(ctx["admin"]),
    )
    assert released.status_code == 200, released.content
    assert ScopedHalt.objects.get(id=halt_id).active is False

    # Wallet halt must reference a wallet in this project.
    bad = _post(
        client, f"/api/v1/projects/{pid}/scoped-halts",
        {"scope": "wallet", "scope_id": str(ctx["project"].id), "reason": "x"},
        _headers(ctx["owner"]),
    )
    assert bad.status_code == 422, bad.content


@pytest.mark.django_db
def test_policy_rule_set_scope_authorization_and_rollback(ctx):
    client = Client()
    pid = ctx["project"].id
    rules = [{"id": "r1", "action": "approval_quorum", "approvals_required": 1}]
    # Network-scoped rules affect every tenant: staff only.
    denied = _post(
        client, f"/api/v1/projects/{pid}/policy-rule-sets",
        {"scope": "network", "network": "ethereum", "rules": rules},
        _headers(ctx["owner"]),
    )
    assert denied.status_code == 403, denied.content

    created = _post(
        client, f"/api/v1/projects/{pid}/policy-rule-sets",
        {"scope": "project", "rules": rules}, _headers(ctx["owner"]),
    )
    assert created.status_code == 201, created.content
    rule_set_id = created.json()["id"]

    # Creator cannot activate (maker-checker); a second admin can.
    own = _post(
        client,
        f"/api/v1/projects/{pid}/policy-rule-sets/{rule_set_id}/activate",
        {}, _headers(ctx["owner"]),
    )
    assert own.status_code == 422, own.content
    activated = _post(
        client,
        f"/api/v1/projects/{pid}/policy-rule-sets/{rule_set_id}/activate",
        {}, _headers(ctx["admin"]),
    )
    assert activated.status_code == 200, activated.content
    assert activated.json()["status"] == "active"

    rollback = _post(
        client,
        f"/api/v1/projects/{pid}/policy-rule-sets/{rule_set_id}/rollback",
        {}, _headers(ctx["admin"]),
    )
    assert rollback.status_code == 201, rollback.content
    assert rollback.json()["status"] == "draft"
    assert rollback.json()["version"] > activated.json()["version"]


@pytest.mark.django_db
def test_treasury_batches_list_and_dual_approve(ctx):
    client = Client()
    pid = ctx["project"].id
    withdrawal = WithdrawalRequest.objects.create(
        project=ctx["project"], wallet=ctx["wallet"], network=ctx["network"],
        asset=ctx["asset"], destination_address="0x" + "35" * 20,
        amount=1000, idempotency_key="p17-batch-1",
        status=WithdrawalRequest.Status.APPROVED,
        policy_version="project@v1",
        policy_decision={"action": "approval_quorum", "trace": []},
        fee_max_amount=500,
    )
    created = _post(
        client, f"/api/v1/projects/{pid}/treasury-batches",
        {"withdrawal_ids": [str(withdrawal.id)], "label": "morning"},
        _headers(ctx["owner"]),
    )
    assert created.status_code == 201, created.content
    batch_id = created.json()["id"]

    listed = client.get(
        f"/api/v1/projects/{pid}/treasury-batches", **_headers(ctx["admin"])
    )
    assert listed.status_code == 200, listed.content
    rows = listed.json()
    assert rows[0]["id"] == batch_id and rows[0]["label"] == "morning"
    assert rows[0]["members"][0]["id"] == str(withdrawal.id)
    assert rows[0]["members"][0]["amount"] == "1000"

    # Creator cannot approve own batch; second operator can.
    own = _post(
        client, f"/api/v1/projects/{pid}/treasury-batches/{batch_id}/approve",
        {}, _headers(ctx["owner"]),
    )
    assert own.status_code == 422, own.content
    approved = _post(
        client, f"/api/v1/projects/{pid}/treasury-batches/{batch_id}/approve",
        {}, _headers(ctx["admin"]),
    )
    assert approved.status_code == 200, approved.content
    assert TreasuryBatch.objects.get(id=batch_id).status == "approved"


@pytest.mark.django_db
def test_withdrawal_detail_exposes_policy_trace_and_intent(ctx):
    client = Client()
    withdrawal = WithdrawalRequest.objects.create(
        project=ctx["project"], wallet=ctx["wallet"], network=ctx["network"],
        asset=ctx["asset"], destination_address="0x" + "35" * 20,
        amount=2500, idempotency_key="p17-detail-1",
        status=WithdrawalRequest.Status.PENDING_POLICY,
        policy_version="project@v2",
        policy_decision={"action": "approval_quorum", "trace": [{"rule_id": "r1"}]},
        fee_max_amount=700, bound_intent_hash="ab" * 32,
        bound_intent={"operation_id": "x", "amount": "2500"},
        approval_bundle=[{"authority_id": "a1", "signature": "sig"}],
    )
    resp = client.get(
        f"/api/v1/withdrawals/{withdrawal.id}", **_headers(ctx["owner"])
    )
    assert resp.status_code == 200, resp.content
    body = resp.json()
    assert body["policy_version"] == "project@v2"
    assert body["policy_decision"]["trace"][0]["rule_id"] == "r1"
    assert body["fee_max_amount"] == "700"
    assert body["bound_intent_hash"] == "ab" * 32
    assert body["approval_bundle_count"] == 1
    # Bundle signatures are never exposed to the console.
    assert "sig" not in json.dumps(body)
    assert body["asset_identity"].startswith("ethereum:")


@pytest.mark.django_db
def test_wallet_reconciliation_endpoint_tenant_scoped(ctx):
    client = Client()
    pid = ctx["project"].id
    resp = client.get(
        f"/api/v1/projects/{pid}/reconciliation"
        f"?wallet_id={ctx['wallet'].id}&network=ethereum",
        **_headers(ctx["owner"]),
    )
    assert resp.status_code == 200, resp.content
    body = resp.json()
    assert body["wallet_id"] == str(ctx["wallet"].id)
    assert body["network"] == "ethereum"
    assert isinstance(body["assets"], list) and body["assets"]

    denied = client.get(
        f"/api/v1/projects/{pid}/reconciliation"
        f"?wallet_id={ctx['wallet'].id}&network=ethereum",
        **_headers(ctx["outsider"]),
    )
    assert denied.status_code == 404


@pytest.mark.django_db
def test_wallet_purpose_and_group_labels(ctx):
    client = Client()
    created = _post(
        client, "/api/v1/wallets",
        {
            "project_id": str(ctx["project"].id), "label": "payouts-eu",
            "purpose": "payout", "group_label": "eu",
        },
        _headers(ctx["owner"]),
    )
    assert created.status_code == 201, created.content
    assert created.json()["purpose"] == "payout"
    assert created.json()["group_label"] == "eu"

    bad = _post(
        client, "/api/v1/wallets",
        {
            "project_id": str(ctx["project"].id), "label": "bad",
            "purpose": "cold-storage-forever",
        },
        _headers(ctx["owner"]),
    )
    assert bad.status_code == 422, bad.content


@pytest.mark.django_db
def test_metrics_disabled_without_token_and_counts_with_token(ctx):
    client = Client()
    assert client.get("/metrics").status_code == 404
    with override_settings(METRICS_TOKEN="synthetic-metrics-token"):
        assert client.get("/metrics").status_code == 403
        resp = client.get(
            "/metrics", HTTP_X_METRICS_TOKEN="synthetic-metrics-token"
        )
    assert resp.status_code == 200
    text = resp.content.decode()
    assert "custodium_withdrawals" in text
    assert "custodium_signer_enabled 0" in text
    # No tenant identifiers in metrics labels.
    assert str(ctx["project"].id) not in text


@pytest.mark.django_db
def test_backup_restore_rehearsal_synthetic(ctx, tmp_path):
    """App-level DR rehearsal: dump, delete, restore, verify.

    This proves the fixture round-trip on synthetic data only; it is
    not a PostgreSQL PITR drill (recorded as such in the runbook).
    """
    out = io.StringIO()
    call_command(
        "dumpdata", "organizations", "projects", "wallets",
        stdout=out, verbosity=0,
    )
    payload = out.getvalue()
    digest = hashlib.sha256(payload.encode()).hexdigest()
    assert len(digest) == 64
    wallet_id = ctx["wallet"].id
    Wallet.objects.filter(id=wallet_id).delete()
    assert not Wallet.objects.filter(id=wallet_id).exists()
    backup = tmp_path / "backup.json"
    backup.write_text(payload)
    call_command("loaddata", str(backup), verbosity=0)
    restored = Wallet.objects.get(id=wallet_id)
    assert restored.label == "treasury-1"


@pytest.mark.django_db
def test_openapi_contract_covers_sdk_surface(ctx):
    from waas.api.router import api

    schema = api.get_openapi_schema()
    paths = schema["paths"]
    for path in (
        "/api/v1/withdrawals", "/api/v1/wallets", "/api/v1/assets",
        "/api/v1/networks", "/api/v1/machine/whoami",
        "/api/v1/transactions/lookup",
        "/api/v1/projects/{project_id}/scoped-halts",
        "/api/v1/projects/{project_id}/treasury-batches",
        "/api/v1/projects/{project_id}/policy-rule-sets",
    ):
        assert path in paths, path
    assert schema["info"]["version"] == "1.0.0"
    # Services remain importable for the console endpoints.
    assert services.create_scoped_halt is not None
