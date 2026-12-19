import json

from pydantic import Field
from sqlalchemy import text
from ulid import ULID

from p2p.domain.draft import compute_draft_hash
from p2p.domain.money import convert_minor, half_up_line_total
from p2p.policy.schema import ProcurementPolicy
from p2p.tools.base import StrictModel, ToolContext, ToolError, ToolMeta, ToolResult


class BuildDraftInput(StrictModel):
    request_id: str
    sku: str
    quantity: int = Field(gt=0, le=1_000_000, strict=True)
    quote_id: str


class BuildDraftOutput(StrictModel):
    draft_id: str
    revision: int
    draft_hash: str
    total_minor: int
    base_total_minor: int


class BuildPODraftTool:
    name = "po.build_draft"
    version = "1"
    side_effect = "write"
    input_model = BuildDraftInput
    output_model = BuildDraftOutput

    def __init__(self, policy: ProcurementPolicy) -> None:
        self.policy = policy

    def run(
        self, context: ToolContext, data: BuildDraftInput
    ) -> ToolResult[BuildDraftOutput]:
        quote = context.session.execute(
            text("""SELECT * FROM price_quotes WHERE quote_id=:quote
              AND request_id=:request AND sku=:sku AND quantity=:quantity AND status='fresh'"""),
            {"quote": data.quote_id, "request": data.request_id,
             "sku": data.sku, "quantity": data.quantity},
        ).mappings().first()
        if quote is None:
            return ToolResult(
                ok=False,
                error=ToolError(
                    code="FRESH_QUOTE_REQUIRED", retryable=False,
                    detail="A fresh quote matching the request is required.",
                ),
                meta=ToolMeta(
                    tool=self.name, version=self.version,
                    input_hash="0" * 64, as_of=context.now,
                ),
            )
        catalog = context.session.execute(
            text("SELECT description,uom FROM catalog_items WHERE sku=:sku AND active=1"),
            {"sku": data.sku},
        ).mappings().first()
        if catalog is None:
            return ToolResult(
                ok=False,
                error=ToolError(
                    code="SKU_UNKNOWN", retryable=False,
                    detail="The requested catalog item is not active.",
                ),
                meta=ToolMeta(
                    tool=self.name, version=self.version,
                    input_hash="0" * 64, as_of=context.now,
                ),
            )

        line_total = half_up_line_total(data.quantity, int(quote["unit_price_micro"]))
        base_total = convert_minor(line_total, quote["fx_rate_to_base"])
        revision = int(context.session.execute(
            text("SELECT COALESCE(MAX(revision),0)+1 FROM po_drafts WHERE request_id=:request"),
            {"request": data.request_id},
        ).scalar_one())
        previous = context.session.execute(
            text("""SELECT draft_id FROM po_drafts WHERE request_id=:request
              ORDER BY revision DESC LIMIT 1"""),
            {"request": data.request_id},
        ).scalar()
        if previous is not None:
            context.session.execute(
                text("UPDATE po_drafts SET status='superseded' WHERE draft_id=:draft"),
                {"draft": previous},
            )
        context.session.execute(
            text("""UPDATE workflow_runs SET revision=:revision WHERE request_id=:request"""),
            {"revision": revision, "request": data.request_id},
        )
        draft_id = f"DRAFT-{ULID()!s}"
        draft_facts = {
            "supplier_id": quote["supplier_id"],
            "currency": quote["currency"],
            "subtotal_minor": line_total,
            "tax_minor": 0,
            "total_minor": line_total,
            "base_total_minor": base_total,
        }
        line_facts = [{
            "line_no": 1,
            "sku": data.sku,
            "quantity": data.quantity,
            "unit_price_micro": int(quote["unit_price_micro"]),
            "line_total_minor": line_total,
            "quote_id": quote["quote_id"],
        }]
        draft_hash = compute_draft_hash(draft_facts, line_facts)
        context.session.execute(
            text("""INSERT INTO po_drafts
              (draft_id,request_id,revision,supplier_id,currency,subtotal_minor,tax_minor,total_minor,
               base_total_minor,draft_hash,citations_json,narrative,status,supersedes_draft_id)
              VALUES (:draft,:request,:revision,:supplier,:currency,:subtotal,0,:total,:base,:hash,
               :citations,NULL,'draft',:supersedes)"""),
            {
                "draft": draft_id, "request": data.request_id, "revision": revision,
                "supplier": quote["supplier_id"], "currency": quote["currency"],
                "subtotal": line_total, "total": line_total, "base": base_total,
                "hash": draft_hash,
                "citations": json.dumps([{
                    "rule_id": "PRICE-001",
                    "clause": quote["contract_id"],
                    "source_ref": f"quote:{quote['quote_id']}",
                }], sort_keys=True),
                "supersedes": previous,
            },
        )
        context.session.execute(
            text("""INSERT INTO po_draft_lines
              (draft_id,line_no,sku,description,quantity,uom,unit_price_micro,line_total_minor,quote_id)
              VALUES (:draft,1,:sku,:description,:quantity,:uom,:unit,:total,:quote)"""),
            {"draft": draft_id, "sku": data.sku, "description": catalog["description"],
             "quantity": data.quantity, "uom": catalog["uom"],
             "unit": quote["unit_price_micro"], "total": line_total,
             "quote": quote["quote_id"]},
        )
        return ToolResult(
            ok=True,
            data=BuildDraftOutput(
                draft_id=draft_id, revision=revision, draft_hash=draft_hash,
                total_minor=line_total, base_total_minor=base_total,
            ),
            meta=ToolMeta(
                tool=self.name, version=self.version,
                input_hash="0" * 64, as_of=context.now,
            ),
        )
