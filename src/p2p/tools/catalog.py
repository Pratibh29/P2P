from pydantic import Field
from sqlalchemy import text

from p2p.tools.base import StrictModel, ToolContext, ToolMeta, ToolResult


class ResolveSuppliersInput(StrictModel):
    sku: str


class ResolveSuppliersOutput(StrictModel):
    category: str | None = None
    candidate_supplier_ids: list[str] = Field(default_factory=list)


class ResolveSuppliersTool:
    name = "catalog.resolve_suppliers"
    version = "1"
    side_effect = "read"
    input_model = ResolveSuppliersInput
    output_model = ResolveSuppliersOutput

    def run(
        self, context: ToolContext, data: ResolveSuppliersInput
    ) -> ToolResult[ResolveSuppliersOutput]:
        category = context.session.execute(
            text("SELECT category FROM catalog_items WHERE sku=:sku AND active=1"),
            {"sku": data.sku},
        ).scalar()
        suppliers = context.session.execute(
            text("""SELECT DISTINCT s.supplier_id FROM suppliers s
              JOIN contract_prices c ON c.supplier_id=s.supplier_id
              WHERE s.status='active' AND c.sku=:sku
              ORDER BY s.preferred_rank,s.supplier_id"""),
            {"sku": data.sku},
        ).scalars().all()
        return ToolResult(
            ok=True,
            data=ResolveSuppliersOutput(
                category=str(category) if category is not None else None,
                candidate_supplier_ids=[str(supplier) for supplier in suppliers],
            ),
            meta=ToolMeta(
                tool=self.name, version=self.version,
                input_hash="0" * 64, as_of=context.now,
            ),
        )
