import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any


def draft_hash_payload(draft: Mapping[str, Any],
                       lines: Sequence[Mapping[str, Any]]) -> dict[str, object]:
    return {
        "supplier_id": draft["supplier_id"],
        "currency": draft["currency"],
        "subtotal_minor": int(draft["subtotal_minor"]),
        "tax_minor": int(draft["tax_minor"]),
        "total_minor": int(draft["total_minor"]),
        "base_total_minor": int(draft["base_total_minor"]),
        "lines": [
            {
                "line_no": int(line["line_no"]),
                "sku": line["sku"],
                "quantity": int(line["quantity"]),
                "unit_price_micro": int(line["unit_price_micro"]),
                "line_total_minor": int(line["line_total_minor"]),
                "quote_id": line["quote_id"],
            }
            for line in lines
        ],
    }


def compute_draft_hash(draft: Mapping[str, Any],
                       lines: Sequence[Mapping[str, Any]]) -> str:
    canonical = json.dumps(
        draft_hash_payload(draft, lines),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode()).hexdigest()
