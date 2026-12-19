from typing import Any, cast

from sqlalchemy import text
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from p2p.audit.log import append_audit
from p2p.domain.clock import Clock
from p2p.domain.states import Event, State, transition_target


def apply(
    session: Session,
    request_id: str,
    event: Event,
    clock: Clock,
    reason: str | None = None,
    actor_type: str = "system",
    actor_id: str = "workflow.machine",
) -> State:
    run = session.execute(
        text("SELECT state,version FROM workflow_runs WHERE request_id=:r"),
        {"r": request_id},
    ).mappings().first()
    if run is None:
        raise RuntimeError(f"workflow run missing for {request_id}")
    old_state = State(run["state"])
    try:
        new_state = transition_target(old_state, event)
    except ValueError as exc:
        session.rollback()
        append_audit(
            session,
            request_id,
            "ILLEGAL_TRANSITION",
            old_state,
            None,
            actor_type,
            actor_id,
            {"event": event, "error": str(exc)},
            clock.now().isoformat(),
        )
        session.commit()
        raise

    updated = cast(CursorResult[Any], session.execute(
        text("""UPDATE workflow_runs SET state=:state,reason_code=:reason,
          version=version+1,updated_at=:updated
          WHERE request_id=:r AND state=:old AND version=:version"""),
        {
            "state": new_state,
            "reason": reason,
            "updated": clock.now().isoformat(),
            "r": request_id,
            "old": old_state,
            "version": run["version"],
        },
    ))
    if updated.rowcount != 1:
        raise RuntimeError(f"workflow compare-and-swap failed for {request_id}")
    append_audit(
        session,
        request_id,
        "TRANSITION",
        old_state,
        new_state,
        actor_type,
        actor_id,
        {"event": event, "reason_code": reason},
        clock.now().isoformat(),
    )
    return new_state
