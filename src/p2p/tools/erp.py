from pydantic import Field

from p2p.erp.mock_erp import ERPTransientError, create_po
from p2p.tools.base import StrictModel, ToolContext, ToolError, ToolMeta, ToolResult


class CreatePOInput(StrictModel):
    request_id: str
    draft_id: str
    cost_center_id: str
    fiscal_period: str
    authorization_kind: str
    authorization_ref: str
    simulate_timeout_after_commit: bool = False


class CreatePOOutput(StrictModel):
    po_number: str
    reservation_entry_ids: list[str] = Field(min_length=1)
    replayed: bool


class CreatePOTool:
    name = "erp.create_po"
    version = "1"
    side_effect = "write"
    input_model = CreatePOInput
    output_model = CreatePOOutput

    def run(self, context: ToolContext, data: CreatePOInput) -> ToolResult[CreatePOOutput]:
        meta = ToolMeta(
            tool=self.name, version=self.version,
            input_hash="0" * 64, as_of=context.now,
        )
        try:
            response = create_po(
                context.session,
                data.request_id,
                data.draft_id,
                data.cost_center_id,
                data.fiscal_period,
                data.authorization_kind,
                data.authorization_ref,
                context.now,
                simulate_timeout_after_commit=data.simulate_timeout_after_commit,
            )
        except ERPTransientError as exc:
            return ToolResult(
                ok=False,
                error=ToolError(code="UNAVAILABLE", retryable=True, detail=str(exc)),
                meta=meta,
            )
        except ValueError as exc:
            code = str(exc)
            return ToolResult(
                ok=False,
                error=ToolError(
                    code=code,
                    retryable=code == "ERP_UNAVAILABLE",
                    detail=code,
                ),
                meta=meta,
            )
        return ToolResult(
            ok=True,
            data=CreatePOOutput.model_validate(response),
            meta=meta,
        )
