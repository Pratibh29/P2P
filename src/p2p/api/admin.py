from fastapi import APIRouter, HTTPException
from sqlalchemy import text

from p2p.api.deps import ClockDep, PrincipalDep, SessionDep
from p2p.workflow.runner import reverify_supplier_requests, sweep_workflows

router = APIRouter(prefix="/admin", tags=["admin"])


@router.post("/sweep")
def sweep(
    principal: PrincipalDep, session: SessionDep, clock: ClockDep
) -> dict[str, int]:
    if principal.role != "ops":
        raise HTTPException(403, "ops role is required")
    return sweep_workflows(session, clock)


@router.post("/suppliers/{supplier_id}/remediation")
def supplier_remediation(
    supplier_id: str,
    principal: PrincipalDep,
    session: SessionDep,
    clock: ClockDep,
) -> dict[str, object]:
    if principal.role != "ops":
        raise HTTPException(403, "ops role is required")
    supplier = session.execute(
        text("SELECT 1 FROM suppliers WHERE supplier_id=:id"),
        {"id": supplier_id},
    ).first()
    if supplier is None:
        raise HTTPException(404, "supplier not found")
    return {
        "supplier_id": supplier_id,
        "reverified_requests": reverify_supplier_requests(session, supplier_id, clock),
    }
