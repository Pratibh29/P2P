from typing import Literal

from pydantic import Field

from p2p.policy.engine import (
    PolicyCitation,
    PolicyDecision,
    PolicyFacts,
    PolicyViolation,
    evaluate,
)
from p2p.policy.schema import ProcurementPolicy
from p2p.tools.base import StrictModel, ToolContext, ToolError, ToolMeta, ToolResult


class PolicyToolInput(StrictModel):
    facts: PolicyFacts
    policy_version: str
    policy_hash: str


class PolicyToolOutput(StrictModel):
    outcome: Literal["allow", "require_approval", "deny"]
    required_tier: int
    violations: list[PolicyViolation] = Field(default_factory=list)
    citations: list[PolicyCitation] = Field(default_factory=list)
    split_detected: bool
    aggregate_base_minor: int


class PolicyEvaluationTool:
    version = "1"
    side_effect = "read"

    def __init__(
        self,
        phase: Literal["precheck", "final"],
        policy: ProcurementPolicy,
    ) -> None:
        self.name = f"policy.{phase}"
        self.phase = phase
        self.policy = policy
        self.input_model = PolicyToolInput
        self.output_model = PolicyToolOutput

    def run(
        self, context: ToolContext, data: PolicyToolInput
    ) -> ToolResult[PolicyToolOutput]:
        meta = ToolMeta(
            tool=self.name,
            version=self.version,
            input_hash="0" * 64,
            as_of=context.now,
        )
        if (
            data.facts.phase != self.phase
            or data.policy_version != self.policy.version
            or data.policy_hash != self.policy.content_hash
        ):
            return ToolResult(
                ok=False,
                error=ToolError(
                    code="POLICY_VERSION_MISMATCH",
                    retryable=False,
                    detail="Facts or policy version do not match this policy tool.",
                ),
                meta=meta,
            )
        decision = evaluate(self.phase, data.facts, self.policy)
        output = PolicyToolOutput(
            outcome=decision.outcome,
            required_tier=decision.required_tier,
            violations=list(decision.violations),
            citations=list(decision.citations),
            split_detected=decision.split_detected,
            aggregate_base_minor=decision.aggregate_base_minor,
        )
        return ToolResult(ok=True, data=output, meta=meta)


def as_policy_decision(output: PolicyToolOutput) -> PolicyDecision:
    return PolicyDecision(
        outcome=output.outcome,
        required_tier=output.required_tier,
        violations=tuple(output.violations),
        citations=tuple(output.citations),
        split_detected=output.split_detected,
        aggregate_base_minor=output.aggregate_base_minor,
    )
