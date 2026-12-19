import hashlib
import json
from datetime import datetime
from typing import Any, cast

from sqlalchemy import bindparam, text
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from p2p.audit.log import append_audit
from p2p.config import get_settings
from p2p.domain.draft import compute_draft_hash
from p2p.domain.money import convert_minor, half_up_line_total
from p2p.policy.schema import load_policy


class ERPTransientError(RuntimeError):
    """The ERP outcome may be unknown and must be resolved by idempotency replay."""


def canonical(obj: object) -> str:
    return json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def create_po(session: Session, request_id: str, draft_id: str,
              cost_center_id: str, fiscal_period: str, authorization_kind: str,
              authorization_ref: str, clock_now: datetime,
              simulate_timeout_after_commit: bool = False) -> dict[str, object]:
    bind = session.get_bind()
    with Session(bind) as erp_session, erp_session.begin():
        result = _create_po(
            erp_session, request_id, draft_id, cost_center_id, fiscal_period,
            authorization_kind, authorization_ref, clock_now,
        )
    if simulate_timeout_after_commit and not result["replayed"]:
        raise ERPTransientError("simulated ERP timeout after commit")
    return result


def _create_po(session: Session, request_id: str, draft_id: str,
               cost_center_id: str, fiscal_period: str, authorization_kind: str,
               authorization_ref: str, clock_now: datetime) -> dict[str, object]:
    draft = session.execute(
        text("""SELECT draft_id,request_id,supplier_id,currency,subtotal_minor,tax_minor,total_minor,
          base_total_minor,draft_hash,status FROM po_drafts WHERE draft_id=:d"""),
        {"d": draft_id},
    ).mappings().first()
    if draft is None or draft["request_id"] != request_id:
        raise ValueError("DRAFT_HASH_MISMATCH")
    lines = session.execute(
        text("""SELECT line_no,sku,quantity,unit_price_micro,line_total_minor,quote_id
          FROM po_draft_lines WHERE draft_id=:d ORDER BY line_no"""),
        {"d": draft_id},
    ).mappings().all()
    if not lines:
        raise ValueError("DRAFT_HASH_MISMATCH")
    if any(
        half_up_line_total(int(line["quantity"]), int(line["unit_price_micro"]))
        != int(line["line_total_minor"])
        for line in lines
    ):
        raise ValueError("DRAFT_HASH_MISMATCH")
    if sum(int(line["line_total_minor"]) for line in lines) != int(draft["subtotal_minor"]):
        raise ValueError("DRAFT_HASH_MISMATCH")
    if int(draft["subtotal_minor"]) + int(draft["tax_minor"]) != int(draft["total_minor"]):
        raise ValueError("DRAFT_HASH_MISMATCH")
    if compute_draft_hash(dict(draft), [dict(line) for line in lines]) != draft["draft_hash"]:
        raise ValueError("DRAFT_HASH_MISMATCH")

    payload = {
        "request_id": request_id,
        "draft_hash": draft["draft_hash"],
        "cost_center_id": cost_center_id,
        "fiscal_period": fiscal_period,
        "authorization_kind": authorization_kind,
        "authorization_ref": authorization_ref,
    }
    idem_key = f"po:{request_id}"
    payload_hash = hashlib.sha256(canonical(payload).encode()).hexdigest()
    existing = session.execute(
        text("SELECT payload_hash,response_json FROM erp_idempotency WHERE idem_key=:k"),
        {"k": idem_key},
    ).mappings().first()
    if existing:
        if existing["payload_hash"] != payload_hash:
            raise ValueError("IDEMPOTENCY_CONFLICT")
        response: dict[str, object] = json.loads(existing["response_json"])
        response["replayed"] = True
        append_audit(
            session,
            request_id,
            "ERP_REPLAY",
            None,
            None,
            "system",
            "mock-erp",
            {"po_number": response["po_number"], "draft_hash": draft["draft_hash"]},
            clock_now.isoformat(),
        )
        return response

    quote_ids = {line["quote_id"] for line in lines}
    if None in quote_ids:
        raise ValueError("DRAFT_HASH_MISMATCH")
    quotes = session.execute(
        text("""SELECT quote_id,request_id,supplier_id,sku,quantity,currency,
          unit_price_micro,fx_rate_to_base,expires_at,status
          FROM price_quotes WHERE quote_id IN :quote_ids""").bindparams(
            bindparam("quote_ids", expanding=True)
        ),
        {"quote_ids": list(quote_ids)},
    ).mappings().all()
    quote_by_id = {quote["quote_id"]: quote for quote in quotes}
    if len(quote_by_id) != len(quote_ids):
        raise ValueError("DRAFT_HASH_MISMATCH")
    for line in lines:
        quote = quote_by_id[line["quote_id"]]
        if (
            quote["request_id"] != request_id
            or quote["supplier_id"] != draft["supplier_id"]
            or quote["sku"] != line["sku"]
            or int(quote["quantity"]) != int(line["quantity"])
            or int(quote["unit_price_micro"]) != int(line["unit_price_micro"])
            or quote["status"] != "fresh"
        ):
            raise ValueError("DRAFT_HASH_MISMATCH")
        if datetime.fromisoformat(quote["expires_at"]) <= clock_now:
            raise ValueError("QUOTE_EXPIRED")
    expected_base = sum(
        convert_minor(
            int(line["line_total_minor"]),
            str(quote_by_id[line["quote_id"]]["fx_rate_to_base"]),
        )
        for line in lines
    )
    if expected_base != int(draft["base_total_minor"]):
        raise ValueError("DRAFT_HASH_MISMATCH")

    request = session.execute(
        text("""SELECT cost_center_id,requester_id FROM purchase_requests
          WHERE request_id=:r"""),
        {"r": request_id},
    ).mappings().first()
    if request is None or request["cost_center_id"] != cost_center_id:
        raise ValueError("AUTHORIZATION_INVALID")

    supplier = session.execute(
        text("""SELECT status,sanctions_flag,hold_flag FROM suppliers
          WHERE supplier_id=:s"""),
        {"s": draft["supplier_id"]},
    ).mappings().first()
    if (
        supplier is None
        or supplier["status"] != "active"
        or supplier["sanctions_flag"]
        or supplier["hold_flag"]
    ):
        raise ValueError("SUPPLIER_NOT_ACTIVE")
    latest_screen = session.execute(
        text("""SELECT result,screened_at FROM sanctions_screenings
          WHERE supplier_id=:s ORDER BY screened_at DESC LIMIT 1"""),
        {"s": draft["supplier_id"]},
    ).mappings().first()
    policy = load_policy(get_settings().policy_path)
    if latest_screen is None or latest_screen["result"] != "clear":
        raise ValueError("SUPPLIER_NOT_ACTIVE")
    if (
        (clock_now - datetime.fromisoformat(latest_screen["screened_at"])).total_seconds()
        > policy.sanctions_screen_max_age_days * 86400
    ):
        raise ValueError("SUPPLIER_NOT_ACTIVE")

    if authorization_kind == "human":
        approval = session.execute(
            text("""SELECT a.status,a.draft_id,a.draft_hash,a.required_tier,
              a.approved_total_minor,a.decider_tier,a.decided_by,p.active,p.role,
              pr.requester_id FROM approvals a
              JOIN principals p ON p.user_id=a.decided_by
              JOIN purchase_requests pr ON pr.request_id=a.request_id
              WHERE a.approval_id=:a AND a.request_id=:r"""),
            {"a": authorization_ref, "r": request_id},
        ).mappings().first()
        if (
            approval is None
            or approval["status"] != "approved"
            or approval["draft_id"] != draft_id
            or approval["draft_hash"] != draft["draft_hash"]
            or int(draft["base_total_minor"]) > int(approval["approved_total_minor"])
            or int(approval["decider_tier"] or 0) < int(approval["required_tier"])
            or not approval["active"]
            or approval["role"] not in {"approver", "ops"}
            or approval["decided_by"] == approval["requester_id"]
        ):
            raise ValueError("AUTHORIZATION_INVALID")
    elif authorization_kind == "auto":
        authorization = session.execute(
            text("""SELECT request_id,phase,outcome,required_tier,draft_hash
              FROM policy_decisions WHERE decision_id=:id"""),
            {"id": authorization_ref},
        ).mappings().first()
        if (
            authorization is None
            or authorization["request_id"] != request_id
            or authorization["phase"] != "final"
            or authorization["outcome"] != "allow"
            or int(authorization["required_tier"]) != 0
            or authorization["draft_hash"] != draft["draft_hash"]
        ):
            raise ValueError("AUTHORIZATION_INVALID")
    else:
        raise ValueError("AUTHORIZATION_INVALID")

    amount = int(draft["base_total_minor"])
    budget = cast(CursorResult[Any], session.execute(
        text("""UPDATE erp_budgets SET reserved_minor=reserved_minor+:amount
          WHERE cost_center_id=:cc AND fiscal_period=:fp
          AND allocated_minor-reserved_minor-consumed_minor>=:amount"""),
        {"amount": amount, "cc": cost_center_id, "fp": fiscal_period},
    ))
    if budget.rowcount != 1:
        raise ValueError("BUDGET_INSUFFICIENT")

    session.execute(
        text("""INSERT INTO erp_sequences(sequence_name,next_value)
          VALUES ('po_number',1) ON CONFLICT(sequence_name) DO NOTHING""")
    )
    sequence = session.execute(
        text("""UPDATE erp_sequences SET next_value=next_value+1
          WHERE sequence_name='po_number' RETURNING next_value-1""")
    ).scalar_one()
    po_number = f"PO-{clock_now.strftime('%Y')}-{int(sequence):06d}"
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
    for quote_id in quote_ids:
        session.execute(
            text("UPDATE price_quotes SET status='used' WHERE quote_id=:id"),
            {"id": quote_id},
        )
    response = {"po_number": po_number, "reservation_entry_ids": [entry_id], "replayed": False}
    session.execute(
        text("""INSERT INTO erp_idempotency (idem_key,payload_hash,response_json,created_at)
          VALUES (:key,:hash,:response,:created)"""),
        {"key": idem_key, "hash": payload_hash, "response": canonical(response),
         "created": clock_now.isoformat()},
    )
    append_audit(
        session,
        request_id,
        "ERP_COMMIT",
        None,
        None,
        "system",
        "mock-erp",
        {
            "po_number": po_number,
            "draft_hash": draft["draft_hash"],
            "supplier_id": draft["supplier_id"],
            "supplier_checks": {
                "active": True,
                "documents_valid": True,
                "sanctions_clear_and_fresh": True,
                "hold_flag_clear": True,
            },
            "total_minor": int(draft["total_minor"]),
            "base_total_minor": amount,
        },
        clock_now.isoformat(),
    )
    return response
