from fastapi import APIRouter, HTTPException
from sqlalchemy import text

from p2p.api.deps import ClockDep, PrincipalDep, SessionDep
from p2p.domain.models import ApprovalDecisionSubmission
from p2p.workflow.runner import decide_approval

router = APIRouter(tags=["approvals"])


@router.get("/approvals")
def list_approvals(
    principal: PrincipalDep, session: SessionDep
) -> list[dict[str, object]]:
    if principal.role not in {"approver", "ops"}:
        raise HTTPException(403, "approver role is required")
    rows = session.execute(
        text("""SELECT approval_id,request_id,draft_id,draft_hash,approved_total_minor,
          required_tier,status,requested_at,expires_at,decided_by,decided_at,decision_reason
          FROM approvals ORDER BY requested_at DESC""")
    ).mappings().all()
    return [dict(row) for row in rows]


@router.post("/approvals/{approval_id}/decision")
def approval_decision(
    approval_id: str,
    body: ApprovalDecisionSubmission,
    principal: PrincipalDep,
    session: SessionDep,
    clock: ClockDep,
) -> dict[str, str]:
    if principal.role not in {"approver", "ops"}:
        raise HTTPException(403, "approver role is required")
    try:
        return decide_approval(
            session,
            approval_id,
            principal.user_id,
            body.decision,
            body.reason,
            body.draft_hash,
            clock,
        )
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
