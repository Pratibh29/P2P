from dataclasses import dataclass
from functools import lru_cache
from typing import Annotated

from fastapi import Depends, Header, HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.config import get_settings
from p2p.db.session import get_session
from p2p.domain.clock import Clock
from p2p.llm.fake import FakeLLM
from p2p.llm.port import LLMPort

SessionDep = Annotated[Session, Depends(get_session)]


def get_clock() -> Clock:
    return Clock()


ClockDep = Annotated[Clock, Depends(get_clock)]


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


@lru_cache
def get_llm() -> LLMPort:
    settings = get_settings()
    if settings.llm_provider == "fake":
        return FakeLLM()
    if not settings.anthropic_api_key:
        raise HTTPException(503, "ANTHROPIC_API_KEY is required for the Anthropic adapter")
    try:
        from anthropic import Anthropic  # type: ignore[import-not-found]
    except ImportError as exc:
        raise HTTPException(503, "Install the optional 'llm' dependency to enable Anthropic") from exc
    from p2p.llm.anthropic import AnthropicLLM

    return AnthropicLLM(
        Anthropic(api_key=settings.anthropic_api_key),
        model=settings.llm_model,
        max_tokens=settings.llm_max_tokens,
    )


LLMDep = Annotated[LLMPort, Depends(get_llm)]


def require_role(principal: Principal, *roles: str) -> None:
    if principal.role not in roles:
        raise HTTPException(403, "principal does not have the required role")
