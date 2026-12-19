from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Query
from sqlalchemy import text

from p2p.api.deps import PrincipalDep, SessionDep
from p2p.domain.clock import Clock
from p2p.domain.models import PurchaseRequestInput, PurchaseRequestSubmission
from p2p.domain.states import Event, State
from p2p.workflow.runner import release_budget_commitment, submit, transition

router = APIRouter(tags=["requests"])


def _request_row(session, request_id: str):
    return session.execute(
        text("""SELECT pr.*,wr.state,wr.reason_code,wr.version,wr.revision
          FROM purchase_requests pr JOIN workflow_runs wr USING(request_id)
          WHERE pr.request_id=:r"""),
        {"r": request_id},
    ).mappings().first()


def ensure_request_access(session, request_id: str, principal) -> None:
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
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
) -> dict:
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
    request_id, replayed = submit(session, idempotency_key, request, Clock())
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
def get_request(request_id: str, principal: PrincipalDep, session: SessionDep) -> dict:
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
    reason: Annotated[str, Query(min_length=1, max_length=500)] = "cancelled by requester",
) -> dict:
    ensure_request_access(session, request_id, principal)
    row = session.execute(
        text("SELECT state FROM workflow_runs WHERE request_id=:r"),
        {"r": request_id},
    ).mappings().first()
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
               Clock(), "CANCELLED")
    session.commit()
    return get_request(request_id, principal, session)
