import hashlib
import json
import re
from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Query
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.engine import RowMapping
from sqlalchemy.orm import Session

from p2p.api.deps import ClockDep, LLMDep, Principal, PrincipalDep, SessionDep
from p2p.audit.log import append_audit
from p2p.config import get_settings
from p2p.domain.models import (
    PurchaseRequestInput,
    PurchaseRequestSubmission,
    RequestTextSubmission,
)
from p2p.domain.states import Event, State
from p2p.llm.numeric_guard import numeric_guard
from p2p.workflow.runner import new_id, release_budget_commitment, submit, transition

router = APIRouter(tags=["requests"])


@router.post("/requests/extract")
def extract_request(
    body: RequestTextSubmission,
    principal: PrincipalDep,
    llm: LLMDep,
    session: SessionDep,
    clock: ClockDep,
) -> dict[str, object]:
    if principal.role not in {"requester", "ops"}:
        raise HTTPException(403, "requester role is required")
    extraction_id = new_id("LLM")
    input_hash = hashlib.sha256(body.text.encode("utf-8")).hexdigest()
    settings = get_settings()
    try:
        request = llm.extract_request(body.text)
    except (json.JSONDecodeError, ValidationError) as exc:
        append_audit(
            session,
            extraction_id,
            "LLM_OUTPUT",
            None,
            None,
            "llm",
            settings.llm_provider,
            {
                "principal_id": principal.user_id,
                "input_sha256": input_hash,
                "outcome": "needs_clarification",
            },
            clock.now().isoformat(),
        )
        session.commit()
        raise HTTPException(
            422,
            "NEEDS_CLARIFICATION",
            headers={"X-LLM-Extraction-ID": extraction_id},
        ) from exc
    candidate = request.model_dump(mode="json") if request is not None else None
    status = "needs_confirmation" if candidate is not None else "needs_clarification"
    append_audit(
        session,
        extraction_id,
        "LLM_OUTPUT",
        None,
        None,
        "llm",
        settings.llm_provider,
        {
            "principal_id": principal.user_id,
            "input_sha256": input_hash,
            "outcome": status,
            "candidate": candidate,
        },
        clock.now().isoformat(),
    )
    session.commit()
    result: dict[str, object] = {"status": status, "extraction_id": extraction_id}
    if candidate is not None:
        result["request"] = candidate
    return result


def _request_row(session: Session, request_id: str) -> RowMapping | None:
    return session.execute(
        text("""SELECT pr.*,wr.state,wr.reason_code,wr.version,wr.revision
          FROM purchase_requests pr JOIN workflow_runs wr USING(request_id)
          WHERE pr.request_id=:r"""),
        {"r": request_id},
    ).mappings().first()


def ensure_request_access(
    session: Session, request_id: str, principal: Principal
) -> None:
    row = session.execute(
        text("SELECT requester_id FROM purchase_requests WHERE request_id=:r"),
        {"r": request_id},
    ).first()
    if row is None:
        raise HTTPException(404, "request not found")
    if row[0] != principal.user_id and principal.role not in {"approver", "ops"}:
        raise HTTPException(403, "request is outside principal scope")


@router.post("/requests", status_code=200)
def create_request(
    body: PurchaseRequestSubmission,
    principal: PrincipalDep,
    session: SessionDep,
    clock: ClockDep,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
) -> dict[str, object]:
    if principal.role not in {"requester", "ops"}:
        raise HTTPException(403, "requester role is required")
    request = PurchaseRequestInput(
        requester=principal.user_id,
        cost_center=body.cost_center,
        sku=body.sku,
        quantity=body.quantity,
        urgency=body.urgency,
        need_by_date=body.need_by_date,
        justification=body.justification,
        acknowledges_duplicate_of=body.acknowledges_duplicate_of,
    )
    request_id, replayed = submit(session, idempotency_key, request, clock)
    return get_request(request_id, principal, session) | {"replayed": replayed}


@router.get("/requests")
def list_requests(
    principal: PrincipalDep,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[dict[str, object]]:
    if principal.role in {"approver", "ops"}:
        rows = session.execute(
            text("""SELECT pr.request_id,pr.requester_id,pr.cost_center_id,pr.sku,
              pr.quantity,pr.urgency,wr.state,wr.reason_code,pr.created_at
              FROM purchase_requests pr JOIN workflow_runs wr USING(request_id)
              ORDER BY pr.created_at DESC LIMIT :limit"""),
            {"limit": limit},
        ).mappings().all()
    else:
        rows = session.execute(
            text("""SELECT pr.request_id,pr.requester_id,pr.cost_center_id,pr.sku,
              pr.quantity,pr.urgency,wr.state,wr.reason_code,pr.created_at
              FROM purchase_requests pr JOIN workflow_runs wr USING(request_id)
              WHERE pr.requester_id=:requester
              ORDER BY pr.created_at DESC LIMIT :limit"""),
            {"requester": principal.user_id, "limit": limit},
        ).mappings().all()
    return [dict(row) for row in rows]


@router.get("/requests/{request_id}")
def get_request(
    request_id: str, principal: PrincipalDep, session: SessionDep
) -> dict[str, object]:
    ensure_request_access(session, request_id, principal)
    row = _request_row(session, request_id)
    if row is None:
        raise HTTPException(404, "request not found")
    draft = session.execute(
        text("""SELECT draft_id,revision,supplier_id,currency,subtotal_minor,tax_minor,total_minor,
          base_total_minor,draft_hash,citations_json,status
          FROM po_drafts WHERE request_id=:r ORDER BY revision DESC LIMIT 1"""),
        {"r": request_id},
    ).mappings().first()
    po = session.execute(
        text("""SELECT po_number,total_minor,base_total_minor,status
          FROM erp_purchase_orders WHERE request_id=:r"""),
        {"r": request_id},
    ).mappings().first()
    return {
        "request_id": request_id,
        "requester": row["requester_id"],
        "cost_center": row["cost_center_id"],
        "sku": row["sku"],
        "quantity": row["quantity"],
        "urgency": row["urgency"],
        "state": row["state"],
        "reason_code": row["reason_code"],
        "version": row["version"],
        "revision": row["revision"],
        "draft": dict(draft) if draft else None,
        "purchase_order": dict(po) if po else None,
    }


@router.post("/requests/{request_id}/cancel")
def cancel_request(
    request_id: str,
    principal: PrincipalDep,
    session: SessionDep,
    clock: ClockDep,
    reason: Annotated[str, Query(min_length=1, max_length=500)] = "cancelled by requester",
) -> dict[str, object]:
    ensure_request_access(session, request_id, principal)
    row = session.execute(
        text("SELECT state FROM workflow_runs WHERE request_id=:r"),
        {"r": request_id},
    ).mappings().first()
    if row is None:
        raise HTTPException(404, "workflow run not found")
    state = State(row["state"])
    if state in {State.COMPLETED, State.REJECTED, State.CANCELLED, State.EXPIRED, State.FAILED}:
        raise HTTPException(409, "request is already terminal")
    if state == State.COMMITTING:
        raise HTTPException(409, "request cannot be cancelled while ERP commit is in progress")
    session.execute(
        text("""UPDATE approvals SET status='superseded'
          WHERE request_id=:r AND status='pending'"""),
        {"r": request_id},
    )
    release_budget_commitment(session, request_id)
    transition(session, request_id, Event.CANCEL.value, State.CANCELLED,
               clock, "CANCELLED")
    session.commit()
    return get_request(request_id, principal, session)


@router.post("/requests/{request_id}/advisory-summary")
def advisory_summary(
    request_id: str,
    principal: PrincipalDep,
    session: SessionDep,
    clock: ClockDep,
    llm: LLMDep,
) -> dict[str, str]:
    ensure_request_access(session, request_id, principal)
    if principal.role not in {"approver", "ops"}:
        raise HTTPException(403, "approver role is required")
    draft = session.execute(
        text("""SELECT draft_id,supplier_id,currency,subtotal_minor,tax_minor,total_minor,
          base_total_minor,draft_hash,citations_json FROM po_drafts
          WHERE request_id=:request ORDER BY revision DESC LIMIT 1"""),
        {"request": request_id},
    ).mappings().first()
    if draft is None:
        raise HTTPException(409, "request has no purchase-order draft")
    decisions = session.execute(
        text("""SELECT phase,outcome,required_tier,violations_json,citations_json
          FROM policy_decisions WHERE request_id=:request
          ORDER BY evaluated_at"""),
        {"request": request_id},
    ).mappings().all()
    decision_summaries = [
        f"{item['phase']}:{item['outcome']} tier {item['required_tier']}; "
        f"violations={item['violations_json']}"
        for item in decisions
    ]
    draft_payload = {
        key: draft[key]
        for key in (
            "draft_id", "supplier_id", "currency", "subtotal_minor", "tax_minor",
            "total_minor", "base_total_minor", "draft_hash", "citations_json",
        )
    }
    summary = llm.summarize_for_approver(draft_payload, decision_summaries)
    allowed_numbers = {
        str(value)
        for value in (
            draft["subtotal_minor"], draft["tax_minor"], draft["total_minor"],
            draft["base_total_minor"],
        )
    }
    for decision in decisions:
        allowed_numbers.add(str(decision["required_tier"]))
        for violation in json.loads(decision["violations_json"]):
            allowed_numbers.update(
                str(number)
                for number in re.findall(
                    r"(?<![\w.-])[-+]?\d+(?:\.\d+)?", violation.get("detail", "")
                )
            )
    safe_summary = numeric_guard(summary, allowed_numbers)
    state = session.execute(
        text("SELECT state FROM workflow_runs WHERE request_id=:request"),
        {"request": request_id},
    ).scalar_one()
    settings = get_settings()
    session.execute(
        text("UPDATE po_drafts SET narrative=:narrative WHERE draft_id=:draft"),
        {"narrative": safe_summary, "draft": draft["draft_id"]},
    )
    append_audit(
        session,
        request_id,
        "LLM_OUTPUT",
        state,
        state,
        "llm",
        settings.llm_provider,
        {
            "draft_id": draft["draft_id"],
            "draft_hash": draft["draft_hash"],
            "summary": safe_summary,
        },
        clock.now().isoformat(),
    )
    session.commit()
    return {"draft_id": draft["draft_id"], "summary": safe_summary}
