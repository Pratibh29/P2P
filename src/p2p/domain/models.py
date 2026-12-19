from datetime import date
from typing import Literal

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
