import hashlib
from datetime import timedelta

from pydantic import Field
from sqlalchemy import text
from ulid import ULID

from p2p.domain.money import convert_minor, half_up_line_total
from p2p.policy.schema import ProcurementPolicy
from p2p.tools.base import StrictModel, ToolContext, ToolError, ToolMeta, ToolResult


class QuoteInput(StrictModel):
    request_id: str
    supplier_id: str
    sku: str
    quantity: int = Field(gt=0, le=1_000_000, strict=True)
    quote_revision: int = Field(ge=1, strict=True)


class QuoteOutput(StrictModel):
    quote_id: str
    supplier_id: str
    sku: str
    quantity: int
    currency: str
    unit_price_micro: int
    line_total_minor: int
    base_total_minor: int
    contract_id: str
    contract_price_id: str
    fx_rate_to_base: str
    price_source_hash: str
    expires_at: str


class PriceQuoteTool:
    name = "pricing.quote"
    version = "1"
    side_effect = "write"
    input_model = QuoteInput
    output_model = QuoteOutput

    def __init__(self, policy: ProcurementPolicy) -> None:
        self.policy = policy

    def _error(
        self, context: ToolContext, code: str, detail: str
    ) -> ToolResult[QuoteOutput]:
        return ToolResult(
            ok=False,
            error=ToolError(code=code, retryable=False, detail=detail),
            meta=ToolMeta(
                tool=self.name, version=self.version,
                input_hash="0" * 64, as_of=context.now,
            ),
        )

    def run(self, context: ToolContext, data: QuoteInput) -> ToolResult[QuoteOutput]:
        contract = context.session.execute(
            text("""SELECT contract_price_id,contract_id,currency FROM contract_prices
              WHERE supplier_id=:supplier AND sku=:sku
              AND valid_from<=:today AND valid_to>=:today"""),
            {"supplier": data.supplier_id, "sku": data.sku,
             "today": context.now.date().isoformat()},
        ).mappings().first()
        if contract is None:
            return self._error(context, "NO_CONTRACT_PRICE", "No active contract price.")
        price = context.session.execute(
            text("""SELECT min_qty,unit_price_micro FROM price_tiers
              WHERE contract_price_id=:contract AND min_qty<=:quantity
              AND (max_qty IS NULL OR max_qty>=:quantity)
              ORDER BY min_qty DESC LIMIT 1"""),
            {"contract": contract["contract_price_id"], "quantity": data.quantity},
        ).mappings().first()
        if price is None:
            return self._error(context, "QTY_BELOW_MIN", "No price tier covers this quantity.")
        rate = "1"
        if contract["currency"] != self.policy.base_currency:
            selected_rate = context.session.execute(
                text("""SELECT rate_text FROM fx_rates WHERE from_ccy=:source
                  AND to_ccy=:target AND as_of<=:now ORDER BY as_of DESC LIMIT 1"""),
                {"source": contract["currency"], "target": self.policy.base_currency,
                 "now": context.now.isoformat()},
            ).scalar()
            if selected_rate is None:
                return self._error(
                    context, "CURRENCY_UNSUPPORTED", "No applicable FX rate is available."
                )
            rate = str(selected_rate)
        line_total = half_up_line_total(data.quantity, int(price["unit_price_micro"]))
        base_total = convert_minor(line_total, rate)
        source_hash = hashlib.sha256(
            f"{contract['contract_price_id']}|{contract['contract_id']}|{data.sku}|"
            f"{data.quantity}|{price['unit_price_micro']}".encode()
        ).hexdigest()
        quote_id = f"QUOTE-{ULID()!s}"
        expires_at = context.now + timedelta(hours=self.policy.quote_ttl_hours)
        context.session.execute(
            text("""UPDATE price_quotes SET status='superseded'
              WHERE request_id=:request AND status='fresh'"""),
            {"request": data.request_id},
        )
        context.session.execute(
            text("""INSERT INTO price_quotes
              (quote_id,request_id,supplier_id,sku,quantity,currency,unit_price_micro,
               tier_min_qty,contract_id,contract_price_id,fx_rate_to_base,price_source_hash,
               issued_at,expires_at,status)
              VALUES (:id,:request,:supplier,:sku,:quantity,:currency,:unit,:min_quantity,
               :contract,:contract_price,:rate,:source,:issued,:expires,'fresh')"""),
            {"id": quote_id, "request": data.request_id, "supplier": data.supplier_id,
             "sku": data.sku, "quantity": data.quantity, "currency": contract["currency"],
             "unit": price["unit_price_micro"], "min_quantity": price["min_qty"],
             "contract": contract["contract_id"], "contract_price": contract["contract_price_id"],
             "rate": rate, "source": source_hash, "issued": context.now.isoformat(),
             "expires": expires_at.isoformat()},
        )
        return ToolResult(
            ok=True,
            data=QuoteOutput(
                quote_id=quote_id, supplier_id=data.supplier_id, sku=data.sku,
                quantity=data.quantity, currency=contract["currency"],
                unit_price_micro=int(price["unit_price_micro"]),
                line_total_minor=line_total, base_total_minor=base_total,
                contract_id=contract["contract_id"],
                contract_price_id=contract["contract_price_id"],
                fx_rate_to_base=rate, price_source_hash=source_hash,
                expires_at=expires_at.isoformat(),
            ),
            meta=ToolMeta(
                tool=self.name, version=self.version,
                input_hash="0" * 64, as_of=context.now,
            ),
        )
