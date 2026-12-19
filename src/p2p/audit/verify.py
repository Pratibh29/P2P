import json

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.audit.log import verify_hash_chain
from p2p.domain.states import Event, State, transition_target


def verify_audit(session: Session, request_id: str) -> bool:
    if not verify_hash_chain(session, request_id):
        return False
    rows = session.execute(
        text("""SELECT event_type,from_state,to_state,payload
          FROM audit_events WHERE request_id=:r ORDER BY seq"""),
        {"r": request_id},
    ).mappings().all()
    for row in rows:
        if row["event_type"] != "TRANSITION":
            continue
        try:
            payload = json.loads(row["payload"])
            old_state = State(row["from_state"]) if row["from_state"] else None
            expected = transition_target(old_state, Event(payload["event"]))
            if expected != State(row["to_state"]):
                return False
        except (KeyError, TypeError, ValueError):
            return False
    return True
