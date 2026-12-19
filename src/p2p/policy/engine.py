from dataclasses import dataclass

from p2p.policy.schema import ProcurementPolicy


@dataclass(frozen=True)
class PolicyDecision:
    outcome: str
    required_tier: int
    violations: list[str]
    citations: list[str]
    split_detected: bool = False
    aggregate_base_minor: int = 0


def required_tier(policy: ProcurementPolicy, total_minor: int) -> int:
    if total_minor >= policy.hard_cap_minor:
        raise ValueError("OVER_HARD_CAP")
    for threshold in sorted(policy.tier_thresholds, key=lambda item: item.max_minor):
        if total_minor <= threshold.max_minor:
            return threshold.tier
    return policy.tier_thresholds[-1].tier


def precheck(category: str, requester_active: bool, cost_center_active: bool,
             candidate_suppliers: list[str], policy: ProcurementPolicy) -> PolicyDecision:
    violations: list[str] = []
    citations: list[str] = []
    if not requester_active:
        violations.append("REQUESTER_INACTIVE")
    if not cost_center_active:
        violations.append("COST_CENTER_INACTIVE")
    if category in policy.restricted_categories:
        violations.append("RESTRICTED_CATEGORY")
        citations.append("procurement_v1.yaml:restricted_categories")
    if not candidate_suppliers:
        violations.append("NO_CANDIDATES")
    return PolicyDecision(
        outcome="deny" if violations else "allow",
        required_tier=0,
        violations=violations,
        citations=citations,
    )


def final_policy(policy: ProcurementPolicy, base_total_minor: int,
                 aggregate_base_minor: int, budget_available: bool) -> PolicyDecision:
    if base_total_minor >= policy.hard_cap_minor:
        return PolicyDecision("deny", 0, ["OVER_HARD_CAP"], ["procurement_v1.yaml:hard_cap_minor"])
    if not budget_available:
        return PolicyDecision("deny", 0, ["BUDGET_EXCEEDED"], ["erp_budgets"])
    split_detected = aggregate_base_minor >= policy.hard_cap_minor
    tier = required_tier(policy, aggregate_base_minor)
    return PolicyDecision(
        outcome="require_approval" if tier > 0 else "allow",
        required_tier=tier,
        violations=["SPLIT_PO"] if split_detected else [],
        citations=["procurement_v1.yaml:tier_thresholds"] if tier > 0 else [],
        split_detected=split_detected,
        aggregate_base_minor=aggregate_base_minor,
    )
