from p2p.policy.schema import ProcurementPolicy


def restricted_category(category: str, policy: ProcurementPolicy) -> bool:
    return category in policy.restricted_categories
