"""Deterministic versioned policy rule engine (Phase 15).

Rules are plain JSON dicts stored on ``PolicyRuleSet`` rows. The
engine is a pure function: same rules + same context + same
velocity totals always produce the same decision and trace.
Amounts are integer base units; no FX conversion is performed —
a rule only ever compares amounts in the asset it scopes to.

Rule shape (all fields optional except ``action``)::

    {
      "id": "large-withdrawal",
      "action": "deny" | "approval_quorum" | "auto_approve",
      "approvals_required": 2,          # approval_quorum only
      "operation": "withdrawal",        # or sweep/gas_topup/consolidation
      "min_amount": "1000",             # inclusive, integer string
      "max_amount": "500000",           # inclusive, integer string
      "destination_class": "external",  # external|allowlisted|internal
      "source_class": "customer",       # customer|treasury|gas
      "initiator_roles": ["finance_operator"],
      "velocity": {"window": "rolling_24h"|"calendar_day",
                   "limit": "1000000"},
      "time_window_utc": {"start_hour": 0, "end_hour": 24},
      "fee_ceiling": "5000000000000000" # native-asset base units
    }

Evaluation semantics:
- Deny precedence: any matching deny rule denies, regardless of
  order or of matching allow/quorum rules.
- Otherwise the strictest matching approval quorum wins; an
  auto-approve match only applies when no quorum rule matches.
- Fail closed: when rule sets are supplied but no rule matches,
  the decision is deny. (No active rule sets at all is a
  different state: the legacy per-project policy governs.)
- Velocity: a rule with a velocity limit matches only when
  ``velocity_total + amount`` would exceed the limit, and then
  its action applies (typically deny).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

ACTIONS = {"deny", "approval_quorum", "auto_approve"}
OPERATIONS = {"withdrawal", "sweep", "gas_topup", "consolidation"}
DESTINATION_CLASSES = {"external", "allowlisted", "internal"}
SOURCE_CLASSES = {"customer", "treasury", "gas"}
VELOCITY_WINDOWS = {"rolling_24h", "calendar_day"}
MAX_RULES = 100


class PolicyRuleError(ValueError):
    """A rule set failed validation."""


def _int_field(rule: dict, name: str) -> int | None:
    value = rule.get(name)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise PolicyRuleError(f"rule {rule.get('id')}: {name} must be an integer string")
    text = str(value)
    if not text.isdigit() or len(text) > 78:
        raise PolicyRuleError(f"rule {rule.get('id')}: {name} must be a non-negative integer")
    return int(text)


def validate_rules(rules: object) -> list[dict]:
    """Validate and normalise a rule list; raises PolicyRuleError."""
    if not isinstance(rules, list) or not rules:
        raise PolicyRuleError("rules must be a non-empty list")
    if len(rules) > MAX_RULES:
        raise PolicyRuleError(f"at most {MAX_RULES} rules per rule set")
    seen_ids: set[str] = set()
    normalised: list[dict] = []
    for index, rule in enumerate(rules):
        if not isinstance(rule, dict):
            raise PolicyRuleError(f"rule {index} must be an object")
        rule_id = str(rule.get("id") or f"rule-{index + 1}")
        if rule_id in seen_ids:
            raise PolicyRuleError(f"duplicate rule id {rule_id}")
        seen_ids.add(rule_id)
        action = rule.get("action")
        if action not in ACTIONS:
            raise PolicyRuleError(f"rule {rule_id}: action must be one of {sorted(ACTIONS)}")
        out: dict = {"id": rule_id, "action": action}
        if action == "approval_quorum":
            quorum = rule.get("approvals_required", 1)
            if isinstance(quorum, bool) or not isinstance(quorum, int) or not (1 <= quorum <= 10):
                raise PolicyRuleError(f"rule {rule_id}: approvals_required must be 1..10")
            out["approvals_required"] = quorum
        operation = rule.get("operation")
        if operation is not None:
            if operation not in OPERATIONS:
                raise PolicyRuleError(f"rule {rule_id}: unknown operation {operation}")
            out["operation"] = operation
        for name in ("min_amount", "max_amount", "fee_ceiling"):
            value = _int_field(rule, name)
            if value is not None:
                out[name] = str(value)
        if (
            "min_amount" in out
            and "max_amount" in out
            and int(out["min_amount"]) > int(out["max_amount"])
        ):
            raise PolicyRuleError(f"rule {rule_id}: min_amount exceeds max_amount")
        for name, allowed in (
            ("destination_class", DESTINATION_CLASSES),
            ("source_class", SOURCE_CLASSES),
        ):
            value = rule.get(name)
            if value is not None:
                if value not in allowed:
                    raise PolicyRuleError(f"rule {rule_id}: unknown {name} {value}")
                out[name] = value
        roles = rule.get("initiator_roles")
        if roles is not None:
            if not isinstance(roles, list) or not all(isinstance(r, str) and r for r in roles):
                raise PolicyRuleError(f"rule {rule_id}: initiator_roles must be a list of strings")
            out["initiator_roles"] = list(roles)
        velocity = rule.get("velocity")
        if velocity is not None:
            if not isinstance(velocity, dict) or velocity.get("window") not in VELOCITY_WINDOWS:
                raise PolicyRuleError(f"rule {rule_id}: velocity.window must be one of {sorted(VELOCITY_WINDOWS)}")
            limit = _int_field(velocity, "limit")
            if limit is None or limit <= 0:
                raise PolicyRuleError(f"rule {rule_id}: velocity.limit must be positive")
            out["velocity"] = {"window": velocity["window"], "limit": str(limit)}
        window = rule.get("time_window_utc")
        if window is not None:
            if not isinstance(window, dict):
                raise PolicyRuleError(f"rule {rule_id}: time_window_utc must be an object")
            start, end = window.get("start_hour"), window.get("end_hour")
            if (
                isinstance(start, bool) or isinstance(end, bool)
                or not isinstance(start, int) or not isinstance(end, int)
                or not (0 <= start < end <= 24)
            ):
                raise PolicyRuleError(f"rule {rule_id}: time_window_utc needs 0 <= start < end <= 24")
            out["time_window_utc"] = {"start_hour": start, "end_hour": end}
        unknown = set(rule) - {
            "id", "action", "approvals_required", "operation", "min_amount",
            "max_amount", "fee_ceiling", "destination_class", "source_class",
            "initiator_roles", "velocity", "time_window_utc",
        }
        if unknown:
            raise PolicyRuleError(f"rule {rule_id}: unknown fields {sorted(unknown)}")
        normalised.append(out)
    return normalised


@dataclass
class PolicyContext:
    operation: str
    amount: int
    destination_class: str = "external"
    source_class: str = "customer"
    initiator_role: str = ""
    velocity_totals: dict = field(default_factory=dict)  # window -> int already spent
    now: datetime | None = None


@dataclass
class PolicyDecision:
    action: str  # deny | approval_quorum | auto_approve
    approvals_required: int
    fee_ceiling: int | None
    trace: list[dict]
    matched_rule_ids: list[str]

    def as_dict(self) -> dict:
        return {
            "action": self.action,
            "approvals_required": self.approvals_required,
            "fee_ceiling": str(self.fee_ceiling) if self.fee_ceiling is not None else None,
            "matched_rule_ids": self.matched_rule_ids,
            "trace": self.trace,
        }


def _matches(rule: dict, ctx: PolicyContext, now: datetime) -> tuple[bool, str]:
    if rule.get("operation") and rule["operation"] != ctx.operation:
        return False, "operation mismatch"
    if "min_amount" in rule and ctx.amount < int(rule["min_amount"]):
        return False, "amount below min_amount"
    if "max_amount" in rule and ctx.amount > int(rule["max_amount"]):
        return False, "amount above max_amount"
    if rule.get("destination_class") and rule["destination_class"] != ctx.destination_class:
        return False, "destination_class mismatch"
    if rule.get("source_class") and rule["source_class"] != ctx.source_class:
        return False, "source_class mismatch"
    if rule.get("initiator_roles") and ctx.initiator_role not in rule["initiator_roles"]:
        return False, "initiator role mismatch"
    window = rule.get("time_window_utc")
    if window and not (window["start_hour"] <= now.hour < window["end_hour"]):
        return False, "outside time window"
    velocity = rule.get("velocity")
    if velocity:
        spent = int(ctx.velocity_totals.get(velocity["window"], 0))
        if spent + ctx.amount <= int(velocity["limit"]):
            return False, "velocity within limit"
        return True, f"velocity {velocity['window']} would exceed limit"
    return True, "matched"


def evaluate(rule_sets: list[tuple[str, list[dict]]], ctx: PolicyContext) -> PolicyDecision:
    """Evaluate ``[(scope_label, rules), ...]`` deterministically.

    Scope order does not affect the outcome: deny anywhere wins,
    then the largest quorum, then auto-approve. No match at all
    (with at least one rule set supplied) denies — fail closed.
    """
    now = ctx.now or datetime.now(UTC)
    trace: list[dict] = []
    matched: list[tuple[str, dict]] = []
    for scope, rules in rule_sets:
        for rule in rules:
            hit, reason = _matches(rule, ctx, now)
            trace.append(
                {"scope": scope, "rule_id": rule["id"], "action": rule["action"],
                 "matched": hit, "reason": reason}
            )
            if hit:
                matched.append((scope, rule))
    fee_ceilings = [int(r["fee_ceiling"]) for _, r in matched if "fee_ceiling" in r]
    fee_ceiling = min(fee_ceilings) if fee_ceilings else None
    matched_ids = [r["id"] for _, r in matched]
    if any(r["action"] == "deny" for _, r in matched):
        return PolicyDecision("deny", 0, fee_ceiling, trace, matched_ids)
    quorums = [int(r.get("approvals_required", 1)) for _, r in matched
               if r["action"] == "approval_quorum"]
    if quorums:
        return PolicyDecision("approval_quorum", max(quorums), fee_ceiling, trace, matched_ids)
    if any(r["action"] == "auto_approve" for _, r in matched):
        return PolicyDecision("auto_approve", 0, fee_ceiling, trace, matched_ids)
    trace.append({"scope": "-", "rule_id": "-", "action": "deny",
                  "matched": True, "reason": "no rule matched; fail-closed default"})
    return PolicyDecision("deny", 0, fee_ceiling, trace, matched_ids)
