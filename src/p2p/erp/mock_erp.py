import hashlib
import json
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.orm import Session


def canonical(obj: object) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def create_po(session: Session, request_id: str, draft_id: str,
              cost_center_id: str, fiscal_period: str, authorization_kind: str,
              authorization_ref: str, clock_now: datetime) -> dict:
    draft = session.execute(
        text("""SELECT draft_id,request_id,supplier_id,currency,subtotal_minor,tax_minor,total_minor,
          base_total_minor,draft_hash,status FROM po_drafts WHERE draft_id=:d"""),
        {"d": draft_id},
    ).mappings().first()
    if draft is None:
        raise ValueError("DRAFT_HASH_MISMATCH")
    lines = session.execute(
        text("""SELECT line_no,sku,quantity,unit_price_micro,line_total_minor
          FROM po_draft_lines WHERE draft_id=:d ORDER BY line_no"""),
        {"d": draft_id},
    ).mappings().all()
    payload = {"request_id": request_id, "draft_id": draft_id, "cost_center_id": cost_center_id,
               "fiscal_period": fiscal_period, "authorization": [authorization_kind, authorization_ref]}
    idem_key = f"po:{request_id}"
    payload_hash = hashlib.sha256(canonical(payload).encode()).hexdigest()
    existing = session.execute(
        text("SELECT payload_hash,response_json FROM erp_idempotency WHERE idem_key=:k"),
        {"k": idem_key},
    ).mappings().first()
    if existing:
        if existing["payload_hash"] != payload_hash:
            raise ValueError("IDEMPOTENCY_CONFLICT")
        response = json.loads(existing["response_json"])
        response["replayed"] = True
        return response

    recomputed = sum(int(row["line_total_minor"]) for row in lines)
    if recomputed != int(draft["subtotal_minor"]):
        raise ValueError("DRAFT_HASH_MISMATCH")

    if authorization_kind == "human":
        approval = session.execute(
            text("""SELECT status,draft_hash,required_tier,approved_total_minor,decider_tier
              FROM approvals WHERE approval_id=:a"""),
            {"a": authorization_ref},
        ).mappings().first()
        if (approval is None or approval["status"] != "approved"
                or approval["draft_hash"] != draft["draft_hash"]
                or int(draft["base_total_minor"]) > int(approval["approved_total_minor"])
                or int(approval["decider_tier"] or 0) < int(approval["required_tier"])):
            raise ValueError("AUTHORIZATION_INVALID")
    elif authorization_kind != "auto":
        raise ValueError("AUTHORIZATION_INVALID")

    amount = int(draft["base_total_minor"])
    budget = session.execute(
        text("""UPDATE erp_budgets SET reserved_minor=reserved_minor+:amount
          WHERE cost_center_id=:cc AND fiscal_period=:fp
          AND allocated_minor-reserved_minor-consumed_minor>=:amount"""),
        {"amount": amount, "cc": cost_center_id, "fp": fiscal_period},
    )
    if budget.rowcount != 1:
        raise ValueError("BUDGET_INSUFFICIENT")

    po_number = f"PO-{clock_now.strftime('%Y')}-{request_id[-6:]}"
    session.execute(
        text("""INSERT INTO erp_purchase_orders
          (po_number,request_id,idem_key,draft_hash,supplier_id,currency,total_minor,
           base_total_minor,authorization_kind,authorization_ref,status,created_at)
          VALUES (:po,:request,:idem,:hash,:supplier,:currency,:total,:base,:kind,:ref,'open',:created)"""),
        {
            "po": po_number, "request": request_id, "idem": idem_key, "hash": draft["draft_hash"],
            "supplier": draft["supplier_id"], "currency": draft["currency"],
            "total": draft["total_minor"], "base": draft["base_total_minor"],
            "kind": authorization_kind, "ref": authorization_ref,
            "created": clock_now.isoformat(),
        },
    )
    for line in lines:
        session.execute(
            text("""INSERT INTO erp_po_lines
              (po_number,line_no,sku,quantity,unit_price_micro,line_total_minor)
              VALUES (:po,:line,:sku,:quantity,:price,:total)"""),
            {"po": po_number, "line": line["line_no"], "sku": line["sku"],
             "quantity": line["quantity"], "price": line["unit_price_micro"],
             "total": line["line_total_minor"]},
        )
    entry_id = hashlib.sha256(f"reserve|{po_number}|{amount}".encode()).hexdigest()
    session.execute(
        text("""INSERT INTO erp_ledger_entries
          (entry_id,po_number,cost_center_id,fiscal_period,entry_type,amount_minor,created_at)
          VALUES (:id,:po,:cc,:fp,'RESERVE',:amount,:created)"""),
        {"id": entry_id, "po": po_number, "cc": cost_center_id, "fp": fiscal_period,
         "amount": amount, "created": clock_now.isoformat()},
    )
    response = {"po_number": po_number, "reservation_entry_ids": [entry_id], "replayed": False}
    session.execute(
        text("""INSERT INTO erp_idempotency (idem_key,payload_hash,response_json,created_at)
          VALUES (:key,:hash,:response,:created)"""),
        {"key": idem_key, "hash": payload_hash, "response": canonical(response),
         "created": clock_now.isoformat()},
    )
    return response
