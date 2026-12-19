import hashlib
import json
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictPolicyModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Threshold(StrictPolicyModel):
    max_minor: int = Field(gt=0)
    tier: int = Field(ge=1)


class JurisdictionDocuments(StrictPolicyModel):
    default: list[str]
    jurisdictions: dict[str, list[str]]
    document_validity_required: bool = True


class ApproverTier(StrictPolicyModel):
    tier: int = Field(ge=1)
    max_minor: int = Field(gt=0)


class ProcurementPolicy(StrictPolicyModel):
    version: str
    base_currency: str = Field(pattern=r"^[A-Z]{3}$")
    auto_approval_limit_minor: int = Field(ge=0)
    hard_cap_minor: int = Field(gt=0)
    tier_thresholds: list[Threshold]
    split_window_hours: int = Field(gt=0)
    duplicate_window_hours: int = Field(gt=0)
    supplier_remediation_days: int = Field(gt=0)
    approval_expiry_days: int = Field(gt=0)
    quote_ttl_hours: int = Field(gt=0)
    sanctions_screen_max_age_days: int = Field(gt=0)
    required_documents: JurisdictionDocuments
    non_preferred_supplier_tier_increment: int = Field(ge=0)
    allow_non_preferred_fallback: bool
    approver_tiers: list[ApproverTier]
    restricted_categories: list[str]

    @model_validator(mode="after")
    def validate_policy_order(self) -> "ProcurementPolicy":
        maxima = [threshold.max_minor for threshold in self.tier_thresholds]
        if maxima != sorted(set(maxima)):
            raise ValueError("tier thresholds must be strictly increasing")
        tiers = [tier.tier for tier in self.approver_tiers]
        tier_maxima = [tier.max_minor for tier in self.approver_tiers]
        if tiers != sorted(set(tiers)) or tier_maxima != sorted(set(tier_maxima)):
            raise ValueError("approver tiers must be strictly increasing")
        if [(item.tier, item.max_minor) for item in self.tier_thresholds] != [
            (item.tier, item.max_minor) for item in self.approver_tiers
        ]:
            raise ValueError("tier thresholds and approver tiers must match")
        if self.auto_approval_limit_minor >= self.hard_cap_minor:
            raise ValueError("auto approval limit must be below hard cap")
        if not self.tier_thresholds or not self.approver_tiers:
            raise ValueError("policy requires at least one approval tier")
        return self

    @property
    def content_hash(self) -> str:
        canonical = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()


def load_policy(path: str) -> ProcurementPolicy:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    return ProcurementPolicy.model_validate(raw)
