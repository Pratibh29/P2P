from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.audit.log import verify_audit
from p2p.config import get_settings
from p2p.db.schema import init_db
from p2p.db.seed import seed
from p2p.db.session import engine, get_session
from p2p.domain.clock import Clock
from p2p.domain.models import PurchaseRequestInput
from p2p.workflow.runner import decide_approval, submit

app = FastAPI(title=get_settings().app_name)
SessionDep = Annotated[Session, Depends(get_session)]

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Initialize immediately for embedded/test usage as well as uvicorn startup.
init_db(engine)
with Session(engine) as _startup_session:
    seed(_startup_session)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.post("/requests", status_code=200)
def create_request(
    session: SessionDep,
    request: PurchaseRequestInput,
    idempotency_key: str = Header(..., alias="Idempotency-Key"),
) -> dict:
    request_id, _replayed = submit(session, idempotency_key, request, Clock())
    return get_request(request_id, session)


@app.get("/requests/{request_id}")
def get_request(request_id: str, session: SessionDep) -> dict:
    purchase = session.execute(
        text("SELECT * FROM purchase_requests WHERE request_id=:r"),
        {"r": request_id},
    ).mappings().first()
    if purchase is None:
        raise HTTPException(404, "request not found")
    run = session.execute(
        text("SELECT state,reason_code,version,revision FROM workflow_runs WHERE request_id=:r"),
        {"r": request_id},
    ).mappings().first()
    return {
        "request_id": request_id,
        "state": run["state"] if run else "NOT_FOUND",
        "reason_code": run["reason_code"] if run else None,
        "version": run["version"] if run else 0,
        "revision": run["revision"] if run else 0,
        "sku": purchase["sku"],
        "quantity": purchase["quantity"],
    }


@app.get("/requests/{request_id}/audit")
def get_audit(request_id: str, session: SessionDep) -> list[dict]:
    rows = session.execute(
        text("""SELECT seq,event_type,from_state,to_state,actor_type,actor_id,payload,
          prev_hash,entry_hash,created_at FROM audit_events
          WHERE request_id=:r ORDER BY seq"""),
        {"r": request_id},
    ).mappings().all()
    return [dict(row) for row in rows]


@app.get("/requests/{request_id}/audit/verify")
def audit_verify(request_id: str, session: SessionDep) -> dict:
    return {"valid": verify_audit(session, request_id)}


@app.get("/approvals")
def list_approvals(session: SessionDep) -> list[dict]:
    rows = session.execute(
        text("""SELECT approval_id,request_id,draft_id,draft_hash,approved_total_minor,
          required_tier,status,requested_at,expires_at,decided_by,decided_at
          FROM approvals ORDER BY requested_at DESC""")
    ).mappings().all()
    return [dict(row) for row in rows]


@app.post("/approvals/{approval_id}/decision")
def approval_decision(
    session: SessionDep,
    approval_id: str,
    decision: str,
    approver_id: str,
    draft_hash: str,
    reason: str | None = None,
) -> dict:
    if decision not in {"approve", "reject"}:
        raise HTTPException(422, "decision must be approve or reject")
    try:
        return decide_approval(session, approval_id, approver_id, decision,
                               reason, draft_hash, Clock())
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except TimeoutError as exc:
        raise HTTPException(410, str(exc)) from exc
    except ValueError as exc:
        if str(exc) == "CONFLICTING_DECISION":
            raise HTTPException(409, str(exc)) from exc
        raise HTTPException(422, str(exc)) from exc


@app.post("/requests/{request_id}/cancel")
def cancel_request(session: SessionDep, request_id: str,
                   reason: str = "cancelled by requester") -> dict:
    run = session.execute(
        text("SELECT state,version FROM workflow_runs WHERE request_id=:r"),
        {"r": request_id},
    ).mappings().first()
    if run is None:
        raise HTTPException(404, "request not found")
    if run["state"] in {"COMPLETED", "REJECTED", "CANCELLED", "FAILED"}:
        raise HTTPException(409, "request is already terminal")
    session.execute(
        text("""UPDATE workflow_runs SET state='CANCELLED',reason_code='CANCELLED',
          version=version+1,updated_at=:now WHERE request_id=:r"""),
        {"now": Clock().now().isoformat(), "r": request_id},
    )
    session.commit()
    return get_request(request_id, session)


@app.post("/admin/sweep")
def sweep(session: SessionDep) -> dict:
    now = Clock().now()
    expired = session.execute(
        text("""UPDATE approvals SET status='expired'
          WHERE status='pending' AND expires_at<=:now"""),
        {"now": now.isoformat()},
    ).rowcount
    for row in session.execute(
        text("""SELECT request_id FROM approvals
          WHERE status='expired'""")
    ).mappings():
        run = session.execute(
            text("SELECT state FROM workflow_runs WHERE request_id=:r"),
            {"r": row["request_id"]},
        ).mappings().first()
        if run and run["state"] == "AWAITING_APPROVAL":
            session.execute(
                text("""UPDATE workflow_runs SET state='EXPIRED',reason_code='APPROVAL_EXPIRED',
                  version=version+1,updated_at=:now WHERE request_id=:r"""),
                {"now": now.isoformat(), "r": row["request_id"]},
            )
    session.commit()
    return {"expired_approvals": expired}
