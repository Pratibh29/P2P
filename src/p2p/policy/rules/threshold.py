from p2p.policy.schema import ProcurementPolicy


def tier_for_spend(policy: ProcurementPolicy, total_minor: int) -> int:
    if total_minor < 0:
        raise ValueError("total_minor must be non-negative")
    if total_minor > policy.hard_cap_minor:
        raise ValueError("OVER_HARD_CAP")
    if total_minor <= policy.auto_approval_limit_minor:
        return 0
    for tier in policy.approver_tiers:
        if total_minor <= tier.max_minor:
            return tier.tier
    raise ValueError("OVER_HARD_CAP")
