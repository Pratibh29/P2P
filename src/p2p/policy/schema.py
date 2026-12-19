import hashlib
from pathlib import Path

import yaml
from pydantic import BaseModel


class Threshold(BaseModel):
    max_minor: int
    tier: int


class ProcurementPolicy(BaseModel):
    version: str
    base_currency: str
    hard_cap_minor: int
    tier_thresholds: list[Threshold]
    split_window_hours: int
    supplier_remediation_days: int
    approval_expiry_days: int
    sanctions_screen_max_age_days: int
    restricted_categories: list[str]

    @property
    def content_hash(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()


def load_policy(path: str) -> ProcurementPolicy:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    return ProcurementPolicy.model_validate(raw)
