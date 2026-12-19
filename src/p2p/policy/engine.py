from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict

from p2p.policy.rules.category import restricted_category
from p2p.policy.rules.duplicate import is_unacknowledged_duplicate
from p2p.policy.rules.preferred_vendor import supplier_is_preferred
from p2p.policy.rules.split_po import split_po_detected
from p2p.policy.rules.threshold import tier_for_spend
from p2p.policy.schema import ProcurementPolicy


class PolicyViolation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    rule_id: str
    clause: str
    detail: str


class PolicyCitation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    rule_id: str
    clause: str


class PolicyFacts(BaseModel):
    """Only deterministic facts; free-text justification is intentionally absent."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    phase: Literal["precheck", "final"]
    category: str | None = None
    requester_active: bool | None = None
    cost_center_active: bool | None = None
    candidate_supplier_ids: tuple[str, ...] = ()
    preferred_supplier_ids: tuple[str, ...] = ()
    duplicate_request_id: str | None = None
    acknowledges_duplicate_of: str | None = None
    supplier_id: str | None = None
    is_preferred_supplier: bool | None = None
    base_total_minor: int | None = None
    aggregate_base_minor: int | None = None
    budget_available: bool | None = None
    draft_hash: str | None = None


@dataclass(frozen=True)
class PolicyDecision:
    outcome: Literal["allow", "require_approval", "deny"]
    required_tier: int
    violations: tuple[PolicyViolation, ...]
    citations: tuple[PolicyCitation, ...]
    split_detected: bool = False
    aggregate_base_minor: int = 0


def _citation(rule_id: str, clause: str) -> PolicyCitation:
    return PolicyCitation(rule_id=rule_id, clause=clause)


def _violation(rule_id: str, clause: str, detail: str) -> PolicyViolation:
    return PolicyViolation(rule_id=rule_id, clause=clause, detail=detail)


def evaluate(phase: Literal["precheck", "final"], facts: PolicyFacts,
             policy: ProcurementPolicy) -> PolicyDecision:
    if facts.phase != phase:
        raise ValueError(f"facts phase {facts.phase!r} does not match {phase!r}")

    violations: list[PolicyViolation] = []
    citations: list[PolicyCitation] = []

    if phase == "precheck":
        if facts.requester_active is not True:
            violations.append(_violation(
                "REQ-001", "requester_eligibility", "Requester is not active or eligible."
            ))
        if facts.cost_center_active is not True:
            violations.append(_violation(
                "CC-001", "cost_center_eligibility", "Cost center is not active."
            ))
        if facts.category is None:
            violations.append(_violation("CAT-001", "catalog.category", "SKU category is unknown."))
        elif restricted_category(facts.category, policy):
            violations.append(_violation(
                "CAT-002", "restricted_categories", "Category is restricted by procurement policy."
            ))
            citations.append(_citation("CAT-002", "restricted_categories"))
        if not facts.candidate_supplier_ids:
            violations.append(_violation(
                "SUP-001", "candidate_suppliers", "No candidate supplier is available."
            ))
        if is_unacknowledged_duplicate(
            facts.duplicate_request_id, facts.acknowledges_duplicate_of
        ):
            violations.append(_violation(
                "DUP-001", "duplicate_window_hours",
                "A matching request already exists in the configured duplicate window.",
            ))
            citations.append(_citation("DUP-001", "duplicate_window_hours"))
        return PolicyDecision(
            outcome="deny" if violations else "allow",
            required_tier=0,
            violations=tuple(violations),
            citations=tuple(citations),
        )

    if facts.base_total_minor is None or facts.aggregate_base_minor is None:
        raise ValueError("final policy evaluation requires both base and aggregate totals")
    if facts.budget_available is not True:
        violations.append(_violation(
            "BUD-001", "budget", "Available budget is insufficient for this request."
        ))
        citations.append(_citation("BUD-001", "budget"))

    total = max(facts.base_total_minor, facts.aggregate_base_minor)
    split_detected = split_po_detected(
        facts.base_total_minor, facts.aggregate_base_minor
    )
    if total > policy.hard_cap_minor:
        violations.append(_violation(
            "THR-001", "hard_cap_minor", "Request or aggregated spend exceeds the hard cap."
        ))
        citations.append(_citation("THR-001", "hard_cap_minor"))
        return PolicyDecision(
            "deny", 0, tuple(violations), tuple(citations), split_detected,
            facts.aggregate_base_minor,
        )
    if violations:
        return PolicyDecision(
            "deny", 0, tuple(violations), tuple(citations), split_detected,
            facts.aggregate_base_minor,
        )

    try:
        tier = tier_for_spend(policy, total)
    except ValueError:
        violations.append(_violation(
            "THR-001", "hard_cap_minor", "Spend has no configured approver tier."
        ))
        return PolicyDecision(
            "deny", 0, tuple(violations), (_citation("THR-001", "hard_cap_minor"),),
            split_detected, facts.aggregate_base_minor,
        )

    is_preferred = facts.is_preferred_supplier
    if is_preferred is None and facts.supplier_id and facts.preferred_supplier_ids:
        is_preferred = supplier_is_preferred(facts.supplier_id, facts.preferred_supplier_ids)
    if is_preferred is False:
        if not policy.allow_non_preferred_fallback:
            violation = _violation(
                "SUP-002", "allow_non_preferred_fallback",
                "Selected supplier is not preferred and fallback is prohibited.",
            )
            return PolicyDecision("deny", 0, (violation,),
                                  (_citation("SUP-002", "allow_non_preferred_fallback"),),
                                  split_detected, facts.aggregate_base_minor)
        tier = min(
            tier + policy.non_preferred_supplier_tier_increment,
            max(configured.tier for configured in policy.approver_tiers),
        )
        citations.append(_citation("SUP-002", "allow_non_preferred_fallback"))

    citations.append(_citation("THR-002", "approver_tiers"))
    return PolicyDecision(
        outcome="require_approval" if tier else "allow",
        required_tier=tier,
        violations=tuple(violations),
        citations=tuple(citations),
        split_detected=split_detected,
        aggregate_base_minor=facts.aggregate_base_minor,
    )


def required_tier(policy: ProcurementPolicy, total_minor: int) -> int:
    return tier_for_spend(policy, total_minor)


def precheck(category: str, requester_active: bool, cost_center_active: bool,
             candidate_suppliers: list[str], policy: ProcurementPolicy) -> PolicyDecision:
    facts = PolicyFacts(
        phase="precheck",
        category=category,
        requester_active=requester_active,
        cost_center_active=cost_center_active,
        candidate_supplier_ids=tuple(candidate_suppliers),
    )
    return evaluate("precheck", facts, policy)


def final_policy(policy: ProcurementPolicy, base_total_minor: int,
                 aggregate_base_minor: int, budget_available: bool,
                 supplier_id: str | None = None,
                 is_preferred_supplier: bool | None = None) -> PolicyDecision:
    facts = PolicyFacts(
        phase="final",
        base_total_minor=base_total_minor,
        aggregate_base_minor=aggregate_base_minor,
        budget_available=budget_available,
        supplier_id=supplier_id,
        is_preferred_supplier=is_preferred_supplier,
    )
    return evaluate("final", facts, policy)
