import hashlib
import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session


def canonical_json(payload: dict[str, Any]) -> str:
    def reject_float(value: object) -> None:
        if isinstance(value, float):
            raise TypeError("audit payloads cannot contain floating-point values")
        if isinstance(value, dict):
            for nested in value.values():
                reject_float(nested)
        elif isinstance(value, (list, tuple)):
            for nested in value:
                reject_float(nested)

    reject_float(payload)
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False)


def append_audit(
    session: Session,
    request_id: str,
    event_type: str,
    from_state: str | None,
    to_state: str | None,
    actor_type: str,
    actor_id: str,
    payload: dict[str, Any],
    created_at: str,
) -> str:
    row = session.execute(
        text("SELECT entry_hash FROM audit_events WHERE request_id=:r ORDER BY seq DESC LIMIT 1"),
        {"r": request_id},
    ).first()
    prev_hash = row[0] if row else "0" * 64
    canonical = canonical_json(payload)
    body = f"{prev_hash}|{request_id}|{event_type}|{from_state or ''}|{to_state or ''}|{canonical}"
    entry_hash = hashlib.sha256(body.encode()).hexdigest()
    session.execute(
        text("""INSERT INTO audit_events
          (request_id,event_type,from_state,to_state,actor_type,actor_id,payload,prev_hash,entry_hash,created_at)
          VALUES (:request_id,:event_type,:from_state,:to_state,:actor_type,:actor_id,:payload,:prev_hash,:entry_hash,:created_at)"""),
        {
            "request_id": request_id,
            "event_type": event_type,
            "from_state": from_state,
            "to_state": to_state,
            "actor_type": actor_type,
            "actor_id": actor_id,
            "payload": canonical,
            "prev_hash": prev_hash,
            "entry_hash": entry_hash,
            "created_at": created_at,
        },
    )
    return entry_hash


def verify_hash_chain(session: Session, request_id: str) -> bool:
    rows = session.execute(
        text("""SELECT seq,request_id,event_type,from_state,to_state,actor_type,actor_id,payload,prev_hash,entry_hash
          FROM audit_events WHERE request_id=:r ORDER BY seq"""),
        {"r": request_id},
    ).mappings().all()
    prev = "0" * 64
    for row in rows:
        body = (
            f"{row['prev_hash']}|{row['request_id']}|{row['event_type']}|"
            f"{row['from_state'] or ''}|{row['to_state'] or ''}|{row['payload']}"
        )
        if row["prev_hash"] != prev:
            return False
        if hashlib.sha256(body.encode()).hexdigest() != row["entry_hash"]:
            return False
        prev = row["entry_hash"]
    return True
