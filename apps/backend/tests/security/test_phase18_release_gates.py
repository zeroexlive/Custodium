"""Phase 18 release-gate evaluator tests.

All evidence records constructed here are SYNTHETIC test fixtures. They
prove the machinery refuses tampered/expired/self-attested evidence and
that the shipped registry (no evidence) blocks every chain. They are not
release evidence and satisfy no real gate.
"""

import importlib.util
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]
_spec = importlib.util.spec_from_file_location("release_gates", REPO_ROOT / "scripts" / "release_gates.py")
release_gates = importlib.util.module_from_spec(_spec)
sys.modules["release_gates"] = release_gates
_spec.loader.exec_module(release_gates)

NOW = datetime(2026, 12, 7, tzinfo=UTC)
REGISTRY = release_gates.load_registry()
CHAINS = REGISTRY["chains"]


def synthetic_record(gate, chain=None, **overrides):
    record = {
        "gate_id": gate["id"],
        "chain": chain if gate["scope"] == "chain" else None,
        "decision": "approved",
        "approver": {
            "name": "Synthetic Test Approver",
            "role": gate["approver_roles"][0],
            "independent": True,
        },
        "evidence_refs": [{"uri": "synthetic://test-fixture", "sha256": "a" * 64}],
        "issued_at": (NOW - timedelta(days=1)).isoformat(),
        "expires_at": (NOW + timedelta(days=30)).isoformat(),
    }
    record.update(overrides)
    return release_gates.seal_record(record)


def full_synthetic_evidence(chain):
    return [synthetic_record(g, chain) for g in REGISTRY["gates"]]


def test_shipped_registry_blocks_every_chain_by_default():
    result = release_gates.evaluate(REGISTRY, [], now=NOW)
    assert result["all_eligible"] is False
    for chain in CHAINS:
        assert result["chains"][chain]["status"] == "blocked"
        assert len(result["chains"][chain]["blocking_gates"]) == len(REGISTRY["gates"])


def test_registry_covers_six_chains_and_external_gates():
    # Phase 19 added bitcoin; every chain incl. bitcoin stays blocked.
    assert CHAINS == ["ethereum", "bsc", "tron", "solana", "ton", "bitcoin"]
    gate_ids = {g["id"] for g in REGISTRY["gates"]}
    assert {
        "independent-crypto-review",
        "independent-pentest",
        "legal-compliance-review",
        "production-infra-backup-restore",
        "key-ceremony-real-shares",
        "funded-testnet-qualification",
        "named-written-launch-decision",
    } <= gate_ids


def test_full_synthetic_evidence_makes_only_that_chain_eligible():
    result = release_gates.evaluate(REGISTRY, full_synthetic_evidence("ethereum"), now=NOW)
    assert result["chains"]["ethereum"]["status"] == "eligible"
    for chain in CHAINS:
        if chain != "ethereum":
            assert result["chains"][chain]["status"] == "blocked"
    assert result["all_eligible"] is False


def test_launch_decision_alone_never_launches():
    gate = next(g for g in REGISTRY["gates"] if g["id"] == "named-written-launch-decision")
    result = release_gates.evaluate(REGISTRY, [synthetic_record(gate, "ton")], now=NOW)
    assert result["chains"]["ton"]["status"] == "blocked"
    assert "independent-crypto-review" in result["chains"]["ton"]["blocking_gates"]


def test_tampered_record_refused():
    records = full_synthetic_evidence("bsc")
    records[0] = dict(records[0], decision="approved", approver=dict(records[0]["approver"], name="Mallory"))
    result = release_gates.evaluate(REGISTRY, records, now=NOW)
    assert result["chains"]["bsc"]["status"] == "blocked"
    assert any("tampered" in r for bad in result["invalid_records"] for r in bad["reasons"])


def test_expired_and_stale_records_refused():
    gate = REGISTRY["gates"][0]
    expired = synthetic_record(
        gate,
        issued_at=(NOW - timedelta(days=10)).isoformat(),
        expires_at=(NOW - timedelta(days=1)).isoformat(),
    )
    stale = synthetic_record(
        gate,
        issued_at=(NOW - timedelta(days=gate["max_evidence_age_days"] + 1)).isoformat(),
        expires_at=(NOW + timedelta(days=30)).isoformat(),
    )
    future = synthetic_record(
        gate,
        issued_at=(NOW + timedelta(days=1)).isoformat(),
        expires_at=(NOW + timedelta(days=30)).isoformat(),
    )
    for record in (expired, stale, future):
        result = release_gates.evaluate(REGISTRY, [record], now=NOW)
        assert result["invalid_records"], record
        assert all(c["status"] == "blocked" for c in result["chains"].values())


def test_self_attestation_refused_for_independent_gates():
    gate = next(g for g in REGISTRY["gates"] if g["id"] == "independent-crypto-review")
    record = synthetic_record(
        gate,
        approver={"name": "Project Owner", "role": gate["approver_roles"][0], "independent": False},
    )
    result = release_gates.evaluate(REGISTRY, [record], now=NOW)
    assert any("self-attestation" in r for bad in result["invalid_records"] for r in bad["reasons"])


def test_missing_evidence_refs_and_wrong_role_refused():
    gate = REGISTRY["gates"][0]
    no_refs = synthetic_record(gate, evidence_refs=[])
    bad_digest = synthetic_record(gate, evidence_refs=[{"uri": "synthetic://x", "sha256": "xyz"}])
    wrong_role = synthetic_record(
        gate, approver={"name": "Synthetic", "role": "owner", "independent": True}
    )
    unnamed = synthetic_record(
        gate, approver={"name": " ", "role": gate["approver_roles"][0], "independent": True}
    )
    for record in (no_refs, bad_digest, wrong_role, unnamed):
        result = release_gates.evaluate(REGISTRY, [record], now=NOW)
        assert result["invalid_records"]
        assert result["satisfied_gates"] == []


def test_unknown_gate_and_chain_refused():
    unknown_gate = release_gates.seal_record({"gate_id": "no-such-gate", "decision": "approved"})
    gate = next(g for g in REGISTRY["gates"] if g["scope"] == "chain")
    unknown_chain = synthetic_record(gate, "dogecoin")
    result = release_gates.evaluate(REGISTRY, [unknown_gate, unknown_chain], now=NOW)
    assert len(result["invalid_records"]) == 2
    assert result["satisfied_gates"] == []
