from p2p.policy.schema import ProcurementPolicy


def supplier_is_preferred(supplier_id: str, preferred_supplier_ids: tuple[str, ...]) -> bool:
    return supplier_id in preferred_supplier_ids


def preferred_supplier_fallback_allowed(policy: ProcurementPolicy) -> bool:
    return policy.allow_non_preferred_fallback
