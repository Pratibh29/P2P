from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PurchaseRequestInput(Strict):
    requester: str
    cost_center: str
    sku: str
    quantity: int = Field(gt=0, le=1_000_000)
    urgency: Literal["low", "normal", "high", "critical"] = "normal"
    need_by_date: date | None = None
    justification: str | None = None
    acknowledges_duplicate_of: str | None = None


class PurchaseRequestSubmission(Strict):
    cost_center: str
    sku: str
    quantity: int = Field(gt=0, le=1_000_000, strict=True)
    urgency: Literal["low", "normal", "high", "critical"] = "normal"
    need_by_date: date | None = None
    justification: str | None = None
    acknowledges_duplicate_of: str | None = None


class RequestTextSubmission(Strict):
    text: str = Field(min_length=10, max_length=4_000)


class ApprovalDecisionSubmission(Strict):
    decision: Literal["approve", "reject"]
    reason: str | None = None
    draft_hash: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class Citation(Strict):
    rule_id: str
    clause: str
    source_ref: str


class PurchaseRequest(Strict):
    request_id: str
    requester_id: str
    cost_center_id: str
    sku: str
    quantity: int = Field(gt=0, le=1_000_000, strict=True)
    urgency: Literal["low", "normal", "high", "critical"]
    need_by_date: date | None = None
    justification: str | None = None
    acknowledges_duplicate_of: str | None = None


class PODraftLine(Strict):
    line_no: int = Field(ge=1, strict=True)
    sku: str
    description: str
    quantity: int = Field(gt=0, le=1_000_000, strict=True)
    uom: str
    unit_price_micro: int = Field(gt=0, strict=True)
    line_total_minor: int = Field(ge=0, strict=True)
    source_ref: str


class PODraft(Strict):
    draft_id: str
    request_id: str
    revision: int = Field(ge=1, strict=True)
    supplier_id: str
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
    lines: tuple[PODraftLine, ...] = Field(min_length=1)
    subtotal_minor: int = Field(ge=0, strict=True)
    tax_minor: int = Field(ge=0, strict=True)
    total_minor: int = Field(ge=0, strict=True)
    base_total_minor: int = Field(ge=0, strict=True)
    draft_hash: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    citations: tuple[Citation, ...]
    narrative: str | None = None


class ApprovalDecision(Strict):
    approval_id: str
    approver_id: str
    decision: Literal["approve", "reject"]
    reason: str | None = None
    draft_hash: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class MoneyFacts(Strict):
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
    amount_minor: int = Field(ge=0, strict=True)
    fx_rate: Decimal | None = None
    as_of: datetime | None = None
