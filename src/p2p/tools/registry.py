from p2p.policy.schema import ProcurementPolicy
from p2p.tools.base import ToolRegistry
from p2p.tools.catalog import ResolveSuppliersTool
from p2p.tools.erp import CreatePOTool
from p2p.tools.po_builder import BuildPODraftTool
from p2p.tools.policy import PolicyEvaluationTool
from p2p.tools.pricing import PriceQuoteTool
from p2p.tools.supplier import VerifySupplierTool


def build_registry(policy: ProcurementPolicy) -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(ResolveSuppliersTool())
    registry.register(PolicyEvaluationTool("precheck", policy))
    registry.register(PolicyEvaluationTool("final", policy))
    registry.register(VerifySupplierTool(policy))
    registry.register(PriceQuoteTool(policy))
    registry.register(BuildPODraftTool(policy))
    registry.register(CreatePOTool())
    return registry
