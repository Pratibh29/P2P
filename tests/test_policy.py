from p2p.policy.engine import final_policy, precheck
from p2p.policy.schema import load_policy


def test_precheck_rejects_restricted_category() -> None:
    policy = load_policy("policies/procurement_v1.yaml")
    decision = precheck("LEGAL", True, True, ["SUP-001"], policy)
    assert decision.outcome == "deny"
    assert "RESTRICTED_CATEGORY" in decision.violations


def test_policy_tier_boundaries() -> None:
    policy = load_policy("policies/procurement_v1.yaml")
    result = final_policy(policy, 100, 100, True)
    assert result.required_tier == 1
    result = final_policy(policy, 500000, 500000, True)
    assert result.outcome == "deny"
