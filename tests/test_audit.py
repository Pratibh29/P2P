import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from p2p.audit.log import append_audit, canonical_json
from p2p.audit.verify import verify_audit
from p2p.db.schema import init_db
from p2p.domain.clock import Clock
from p2p.domain.states import Event
from p2p.workflow.machine import apply


def test_machine_applies_cas_transition_and_audits_illegal_event() -> None:
    engine = create_engine("sqlite:///:memory:")
    init_db(engine)
    with Session(engine) as session:
        session.execute(text("""INSERT INTO purchase_requests
          (request_id,submission_key,dedupe_fingerprint,requester_id,cost_center_id,sku,
           quantity,urgency,raw_payload,created_at)
          VALUES ('r1','k1','fp','u1','cc1','sku1',1,'normal','{}','2026-01-01')"""))
        session.execute(text("""INSERT INTO workflow_runs
          (request_id,state,policy_version,created_at,updated_at)
          VALUES ('r1','RECEIVED','v1','2026-01-01','2026-01-01')"""))
        append_audit(session, "r1", "TRANSITION", None, "RECEIVED", "system", "test",
                     {"event": Event.SUBMIT}, "2026-01-01")
        apply(session, "r1", Event.INTAKE_VALID, Clock())
        session.commit()

        with pytest.raises(ValueError, match="illegal workflow transition"):
            apply(session, "r1", Event.INTAKE_VALID, Clock())

        assert session.execute(
            text("SELECT state FROM workflow_runs WHERE request_id='r1'")
        ).scalar_one() == "POLICY_PRECHECK"
        assert session.execute(
            text("SELECT COUNT(*) FROM audit_events WHERE event_type='ILLEGAL_TRANSITION'")
        ).scalar_one() == 1
        assert verify_audit(session, "r1")

        session.execute(text("""INSERT INTO erp_ledger_entries
          (entry_id,po_number,cost_center_id,fiscal_period,entry_type,amount_minor,created_at)
          VALUES ('le1','po1','cc1','2026-01','RESERVE',100,'2026-01-01')"""))
        session.commit()
        for table in ("audit_events", "erp_ledger_entries"):
            with pytest.raises(IntegrityError, match="append-only"):
                session.execute(text(f"UPDATE {table} SET created_at='tampered'"))
            session.rollback()
        assert verify_audit(session, "r1")

        session.execute(text("DROP TRIGGER audit_events_no_update"))
        session.execute(text(
            "UPDATE audit_events SET payload='tampered' WHERE request_id='r1' AND seq=1"
        ))
        session.commit()
        assert not verify_audit(session, "r1")
    engine.dispose()


def test_audit_payload_rejects_float_values() -> None:
    with pytest.raises(TypeError, match="floating-point"):
        canonical_json({"amount": 1.25})
