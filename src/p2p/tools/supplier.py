from datetime import datetime
from typing import Literal

from pydantic import Field
from sqlalchemy import text

from p2p.policy.schema import ProcurementPolicy
from p2p.tools.base import StrictModel, ToolContext, ToolError, ToolMeta, ToolResult


class VerifySupplierInput(StrictModel):
    supplier_id: str
    verification_revision: int = Field(ge=0, strict=True)


class SupplierCheck(StrictModel):
    check_id: str
    passed: bool
    evidence_ref: str


class VerifySupplierOutput(StrictModel):
    verdict: Literal["PASS", "FAIL_HARD", "FAIL_REMEDIABLE"]
    checks: list[SupplierCheck] = Field(default_factory=list)
    missing_documents: list[str] = Field(default_factory=list)


class VerifySupplierTool:
    name = "supplier.verify"
    version = "1"
    side_effect = "read"
    input_model = VerifySupplierInput
    output_model = VerifySupplierOutput

    def __init__(self, policy: ProcurementPolicy) -> None:
        self.policy = policy

    def run(
        self, context: ToolContext, data: VerifySupplierInput
    ) -> ToolResult[VerifySupplierOutput]:
        supplier = context.session.execute(
            text("""SELECT status,sanctions_flag,hold_flag,jurisdiction FROM suppliers
              WHERE supplier_id=:supplier"""),
            {"supplier": data.supplier_id},
        ).mappings().first()
        meta = ToolMeta(
            tool=self.name, version=self.version,
            input_hash="0" * 64, as_of=context.now,
        )
        if supplier is None:
            return ToolResult(
                ok=False,
                error=ToolError(
                    code="SUPPLIER_UNKNOWN", retryable=False,
                    detail="Supplier record was not found.",
                ),
                meta=meta,
            )
        if supplier["status"] != "active" or supplier["sanctions_flag"] or supplier["hold_flag"]:
            return ToolResult(
                ok=True,
                data=VerifySupplierOutput(
                    verdict="FAIL_HARD",
                    checks=[
                        SupplierCheck(
                            check_id="supplier_status",
                            passed=False,
                            evidence_ref=f"supplier:{data.supplier_id}",
                        )
                    ],
                ),
                meta=meta,
            )

        required_documents = self.policy.required_documents.jurisdictions.get(
            supplier["jurisdiction"], self.policy.required_documents.default
        )
        document_rows = context.session.execute(
            text("""SELECT doc_type FROM supplier_documents WHERE supplier_id=:supplier
              AND status='verified'
              AND (valid_from IS NULL OR valid_from<=:today)
              AND (valid_to IS NULL OR valid_to>=:today)"""),
            {"supplier": data.supplier_id, "today": context.now.date().isoformat()},
        ).scalars().all()
        missing_documents = sorted(set(required_documents) - set(document_rows))
        screening = context.session.execute(
            text("""SELECT result,screened_at FROM sanctions_screenings
              WHERE supplier_id=:supplier ORDER BY screened_at DESC LIMIT 1"""),
            {"supplier": data.supplier_id},
        ).mappings().first()
        stale = screening is None
        clear = False
        if screening is not None:
            screened_at = datetime.fromisoformat(screening["screened_at"])
            now = context.now
            if screened_at.tzinfo is None and now.tzinfo is not None:
                screened_at = screened_at.replace(tzinfo=now.tzinfo)
            if now.tzinfo is None and screened_at.tzinfo is not None:
                now = now.replace(tzinfo=screened_at.tzinfo)
            stale = (
                (now - screened_at).total_seconds()
                > self.policy.sanctions_screen_max_age_days * 86400
            )
            clear = screening["result"] == "clear" and not stale
        verdict: Literal["PASS", "FAIL_HARD", "FAIL_REMEDIABLE"]
        if clear and not missing_documents:
            verdict = "PASS"
        elif screening is not None and screening["result"] == "match":
            verdict = "FAIL_HARD"
        else:
            verdict = "FAIL_REMEDIABLE"
        return ToolResult(
            ok=True,
            data=VerifySupplierOutput(
                verdict=verdict,
                checks=[
                    SupplierCheck(
                        check_id="supplier_active",
                        passed=True,
                        evidence_ref=f"supplier:{data.supplier_id}",
                    ),
                    SupplierCheck(
                        check_id="required_documents",
                        passed=not missing_documents,
                        evidence_ref=f"supplier_documents:{data.supplier_id}",
                    ),
                    SupplierCheck(
                        check_id="sanctions_clear_and_fresh",
                        passed=clear,
                        evidence_ref=f"sanctions_screenings:{data.supplier_id}",
                    ),
                ],
                missing_documents=missing_documents,
            ),
            meta=meta,
        )
