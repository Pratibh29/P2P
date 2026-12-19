import json

from fastapi import APIRouter, HTTPException
from sqlalchemy import text

from p2p.api.deps import PrincipalDep, SessionDep
from p2p.api.requests import ensure_request_access
from p2p.audit.verify import verify_audit

router = APIRouter(tags=["audit"])


@router.get("/requests/{request_id}/audit")
def get_audit(
    request_id: str, principal: PrincipalDep, session: SessionDep
) -> list[dict[str, object]]:
    ensure_request_access(session, request_id, principal)
    rows = session.execute(
        text("""SELECT seq,event_type,from_state,to_state,actor_type,actor_id,payload,
          prev_hash,entry_hash,created_at FROM audit_events
          WHERE request_id=:r ORDER BY seq"""),
        {"r": request_id},
    ).mappings().all()
    return [dict(row) for row in rows]


@router.get("/requests/{request_id}/audit/verify")
def audit_verify(
    request_id: str, principal: PrincipalDep, session: SessionDep
) -> dict[str, bool]:
    ensure_request_access(session, request_id, principal)
    return {"valid": verify_audit(session, request_id)}


@router.get("/llm/extractions/{extraction_id}/audit")
def get_extraction_audit(
    extraction_id: str, principal: PrincipalDep, session: SessionDep
) -> dict[str, object]:
    if not extraction_id.startswith("LLM-"):
        raise HTTPException(404, "extraction not found")
    rows = session.execute(
        text("""SELECT seq,event_type,actor_type,actor_id,payload,prev_hash,entry_hash,created_at
          FROM audit_events WHERE request_id=:id ORDER BY seq"""),
        {"id": extraction_id},
    ).mappings().all()
    if not rows:
        raise HTTPException(404, "extraction not found")
    payloads = [json.loads(row["payload"]) for row in rows]
    if (
        principal.role != "ops"
        and any(payload.get("principal_id") != principal.user_id for payload in payloads)
    ):
        raise HTTPException(403, "extraction is outside principal scope")
    return {
        "events": [dict(row) for row in rows],
        "valid": verify_audit(session, extraction_id),
    }
