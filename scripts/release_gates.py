#!/usr/bin/env python3
"""Phase 18 release-gate evaluator — fail closed by construction.

The registry (governance/release-gates.json) lists every gate that must
close before a chain may launch. This evaluator decides, per chain,
whether the supplied evidence records satisfy every applicable gate.

Rules (all fail closed):
- No evidence => every chain BLOCKED. The shipped registry contains no
  evidence and grants no approval.
- An evidence record must be sealed: ``record_sha256`` is the SHA-256 of
  the canonical JSON of every other field. Tampered records are invalid.
- Records must name an approver (name + role). The role must be one of
  the gate's approver_roles. Gates marked requires_independent_approver
  additionally require ``approver.independent == true`` — self-attestation
  by the project cannot satisfy them.
- Records must reference at least one evidence item with a URI and a
  64-hex SHA-256 digest.
- Records must be inside their validity window: issued_at <= now <=
  expires_at, and no older than the gate's max_evidence_age_days.
- Unknown gates/chains, malformed fields, or a decision other than
  "approved" are invalid and satisfy nothing.
- The named-written-launch-decision gate never launches a chain alone:
  a chain is ELIGIBLE only when every global gate and every gate for
  that chain is satisfied.

Exit codes: 0 = every chain eligible, 2 = at least one chain blocked,
1 = usage/registry error. Eligibility here is a necessary condition for
launch, never a sufficient one: enabling production signing remains a
separate owner action outside this script.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_REGISTRY = REPO_ROOT / "governance" / "release-gates.json"
HEX64 = set("0123456789abcdef")


def canonical_json(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def seal_record(record: dict) -> dict:
    """Return a copy of *record* with record_sha256 computed over the rest."""
    body = {k: v for k, v in record.items() if k != "record_sha256"}
    sealed = dict(body)
    sealed["record_sha256"] = hashlib.sha256(canonical_json(body).encode()).hexdigest()
    return sealed


def _parse_time(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


def _is_sha256(value) -> bool:
    return isinstance(value, str) and len(value) == 64 and set(value.lower()) <= HEX64


def load_registry(path: Path = DEFAULT_REGISTRY) -> dict:
    registry = json.loads(Path(path).read_text())
    if registry.get("schema_version") != 1:
        raise ValueError("unsupported registry schema_version")
    chains = registry.get("chains")
    gates = registry.get("gates")
    if not chains or not gates:
        raise ValueError("registry must define chains and gates")
    ids = [g["id"] for g in gates]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate gate ids in registry")
    for gate in gates:
        if gate.get("scope") not in ("global", "chain"):
            raise ValueError(f"gate {gate.get('id')} has invalid scope")
    return registry


def validate_record(record, gate, chains, now):
    """Return a list of rejection reasons; empty means the record satisfies *gate*."""
    reasons = []
    if not isinstance(record, dict):
        return ["record is not an object"]
    if record.get("gate_id") != gate["id"]:
        reasons.append("gate_id mismatch")
    chain = record.get("chain")
    if gate["scope"] == "global":
        if chain is not None:
            reasons.append("global gate record must have chain=null")
    elif chain not in chains:
        reasons.append(f"unknown or missing chain: {chain!r}")
    if record.get("decision") != "approved":
        reasons.append("decision is not 'approved'")

    approver = record.get("approver")
    if not isinstance(approver, dict) or not str(approver.get("name", "")).strip():
        reasons.append("approver.name missing")
        approver = {}
    if approver.get("role") not in gate.get("approver_roles", []):
        reasons.append(f"approver.role {approver.get('role')!r} not allowed for this gate")
    if gate.get("requires_independent_approver") and approver.get("independent") is not True:
        reasons.append("gate requires an independent approver; self-attestation refused")

    refs = record.get("evidence_refs")
    if not isinstance(refs, list) or not refs:
        reasons.append("evidence_refs missing or empty")
    else:
        for ref in refs:
            if not isinstance(ref, dict) or not str(ref.get("uri", "")).strip():
                reasons.append("evidence ref missing uri")
            elif not _is_sha256(ref.get("sha256")):
                reasons.append("evidence ref sha256 is not a 64-hex digest")

    issued = _parse_time(record.get("issued_at"))
    expires = _parse_time(record.get("expires_at"))
    if issued is None:
        reasons.append("issued_at missing or not timezone-aware ISO-8601")
    if expires is None:
        reasons.append("expires_at missing or not timezone-aware ISO-8601")
    if issued is not None and expires is not None:
        if issued > now:
            reasons.append("issued_at is in the future")
        if expires <= now:
            reasons.append("record expired")
        if expires <= issued:
            reasons.append("expires_at not after issued_at")
        max_age = gate.get("max_evidence_age_days")
        if isinstance(max_age, int) and now - issued > timedelta(days=max_age):
            reasons.append(f"evidence older than gate max age ({max_age} days)")

    digest = record.get("record_sha256")
    if not _is_sha256(digest):
        reasons.append("record_sha256 missing or malformed")
    elif seal_record(record)["record_sha256"] != digest.lower():
        reasons.append("record_sha256 mismatch (tampered or unsealed record)")
    return reasons


def evaluate(registry: dict, records, now: datetime | None = None) -> dict:
    now = now or datetime.now(UTC)
    chains = registry["chains"]
    gates = {g["id"]: g for g in registry["gates"]}
    records = records or []

    invalid = []
    satisfied = {}  # (gate_id, chain-or-None) -> record
    for index, record in enumerate(records):
        gate_id = record.get("gate_id") if isinstance(record, dict) else None
        gate = gates.get(gate_id)
        if gate is None:
            invalid.append({"index": index, "gate_id": gate_id, "reasons": ["unknown gate_id"]})
            continue
        reasons = validate_record(record, gate, chains, now)
        if reasons:
            invalid.append({"index": index, "gate_id": gate_id, "reasons": reasons})
            continue
        key = (gate_id, record.get("chain") if gate["scope"] == "chain" else None)
        satisfied[key] = record

    chain_results = {}
    for chain in chains:
        blocking = []
        for gate in registry["gates"]:
            key = (gate["id"], chain if gate["scope"] == "chain" else None)
            if key not in satisfied:
                blocking.append(gate["id"])
        chain_results[chain] = {
            "status": "eligible" if not blocking else "blocked",
            "blocking_gates": blocking,
        }
    return {
        "evaluated_at": now.isoformat(),
        "chains": chain_results,
        "satisfied_gates": sorted(f"{g}:{c or 'global'}" for g, c in satisfied),
        "invalid_records": invalid,
        "all_eligible": all(r["status"] == "eligible" for r in chain_results.values()),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--registry", default=str(DEFAULT_REGISTRY))
    parser.add_argument("--evidence", help="JSON file: list of sealed evidence records")
    parser.add_argument("--json", action="store_true", help="emit machine-readable result")
    args = parser.parse_args(argv)
    try:
        registry = load_registry(Path(args.registry))
        records = json.loads(Path(args.evidence).read_text()) if args.evidence else []
        if not isinstance(records, list):
            raise ValueError("evidence file must contain a JSON list")
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"release-gates: error: {exc}", file=sys.stderr)
        return 1
    result = evaluate(registry, records)
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        for chain, outcome in result["chains"].items():
            print(f"{chain}: {outcome['status'].upper()}")
            for gate_id in outcome["blocking_gates"]:
                print(f"  blocked by: {gate_id}")
        for bad in result["invalid_records"]:
            print(f"invalid record #{bad['index']} ({bad['gate_id']}): {'; '.join(bad['reasons'])}")
        print("Production signing stays OFF; eligibility is necessary, never sufficient.")
    return 0 if result["all_eligible"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
