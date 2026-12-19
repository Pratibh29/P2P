from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Header, HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.db.session import get_session

SessionDep = Annotated[Session, Depends(get_session)]


@dataclass(frozen=True)
class Principal:
    user_id: str
    role: str
    approver_tier: int
    cost_center_scope: str


def get_principal(
    session: SessionDep,
    principal_id: Annotated[str, Header(alias="X-Principal-ID")],
) -> Principal:
    record = session.execute(
        text("""SELECT user_id,role,approver_tier,cost_center_scope,active
          FROM principals WHERE user_id=:id"""),
        {"id": principal_id},
    ).mappings().first()
    if record is None or not record["active"]:
        raise HTTPException(401, "unknown or inactive principal")
    return Principal(
        user_id=record["user_id"],
        role=record["role"],
        approver_tier=record["approver_tier"],
        cost_center_scope=record["cost_center_scope"],
    )


PrincipalDep = Annotated[Principal, Depends(get_principal)]


def require_role(principal: Principal, *roles: str) -> None:
    if principal.role not in roles:
        raise HTTPException(403, "principal does not have the required role")
