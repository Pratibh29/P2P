import hashlib
import json
from datetime import timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session
from ulid import ULID

from p2p.audit.log import append_audit
from p2p.domain.clock import Clock
from p2p.domain.money import half_up_line_total
from p2p.domain.states import State
from p2p.erp.mock_erp import create_po
from p2p.policy.engine import final_policy, precheck
from p2p.policy.schema import load_policy

TERMINAL = {State.COMPLETED, State.REJECTED, State.EXPIRED, State.CANCELLED, State.FAILED,
            State.BLOCKED_SUPPLIER}


def new_id(prefix: str) -> str:
    return f"{prefix}-{ULID()!s}"


def transition(session: Session, request_id: str, event: str, to_state: State,
               clock: Clock, reason: str | None = None) -> None:
    run = session.execute(
        text("SELECT state,version FROM workflow_runs WHERE request_id=:r"),
        {"r": request_id},
    ).mappings().first()
    if run is None:
        raise RuntimeError("workflow run missing")
    old_state = State(run["state"])
    result = session.execute(
        text("""UPDATE workflow_runs SET state=:state,reason_code=:reason,version=version+1,
          updated_at=:updated WHERE request_id=:r AND state=:old AND version=:v"""),
        {"state": to_state, "reason": reason, "updated": clock.now().isoformat(),
         "r": request_id, "old": old_state, "v": run["version"]},
    )
    if result.rowcount != 1:
        raise RuntimeError("CAS transition conflict")
    append_audit(session, request_id, "TRANSITION", old_state, to_state, "system",
                 "workflow.runner", {"event": event}, clock.now().isoformat())


def submit(session: Session, submission_key: str, request, clock: Clock) -> tuple[str, bool]:
    existing = session.execute(
        text("SELECT request_id FROM purchase_requests WHERE submission_key=:k"),
        {"k": submission_key},
    ).first()
    if existing:
        return str(existing[0]), True

    raw = json.dumps(request.model_dump(mode="json"), sort_keys=True)
    fp = hashlib.sha256(
        f"{request.requester}|{request.cost_center}|{request.sku}|{request.quantity}|"
        f"{clock.now().date().isoformat()}".encode()
    ).hexdigest()
    request_id = new_id("PR")
    session.execute(
        text("""INSERT INTO purchase_requests
          (request_id,submission_key,dedupe_fingerprint,requester_id,cost_center_id,sku,
           quantity,urgency,need_by_date,justification,acknowledges_duplicate_of,raw_payload,created_at)
          VALUES (:id,:key,:fp,:requester,:cc,:sku,:qty,:urgency,:need,:just,:ack,:raw,:created)"""),
        {
            "id": request_id, "key": submission_key, "fp": fp,
            "requester": request.requester, "cc": request.cost_center, "sku": request.sku,
            "qty": request.quantity, "urgency": request.urgency,
            "need": request.need_by_date.isoformat() if request.need_by_date else None,
            "just": request.justification, "ack": request.acknowledges_duplicate_of,
            "raw": raw, "created": clock.now().isoformat(),
        },
    )
    policy = load_policy("policies/procurement_v1.yaml")
    session.execute(
        text("""INSERT INTO workflow_runs
          (request_id,state,reason_code,version,policy_version,revision,attempt,
           created_at,updated_at) VALUES (:r,'RECEIVED',NULL,0,:policy,0,0,:now,:now)"""),
        {"r": request_id, "policy": policy.version, "now": clock.now().isoformat()},
    )
    append_audit(session, request_id, "TRANSITION", None, "RECEIVED", "system",
                 "workflow.runner", {"submission_key": submission_key}, clock.now().isoformat())
    session.commit()
    run_until_waiting(session, request_id, clock)
    return request_id, False


def commit_draft(session: Session, request_id: str, clock: Clock) -> None:
    request = session.execute(
        text("SELECT cost_center_id FROM purchase_requests WHERE request_id=:r"),
        {"r": request_id},
    ).mappings().first()
    draft_id = session.execute(
        text("""SELECT draft_id FROM po_drafts WHERE request_id=:r
          ORDER BY revision DESC LIMIT 1"""),
        {"r": request_id},
    ).scalar()
    approval = session.execute(
        text("""SELECT approval_id,status FROM approvals
          WHERE request_id=:r ORDER BY requested_at DESC LIMIT 1"""),
        {"r": request_id},
    ).mappings().first()
    authorization_kind = "human" if approval and approval["status"] == "approved" else "auto"
    authorization_ref = approval["approval_id"] if authorization_kind == "human" else "decision-auto"
    period = clock.now().strftime("%Y-%m")
    try:
        create_po(session, request_id, draft_id, request["cost_center_id"],
                  period, authorization_kind, authorization_ref, clock.now())
    except ValueError as exc:
        transition(session, request_id, "ERP_TRANSIENT", State.FAILED, clock, str(exc))
        return
    session.execute(text("UPDATE po_drafts SET status='committed' WHERE draft_id=:d"), {"d": draft_id})
    transition(session, request_id, "ERP_OK", State.COMPLETED, clock)


def decide_approval(session: Session, approval_id: str, approver_id: str,
                    decision: str, reason: str | None, draft_hash: str,
                    clock: Clock) -> dict:
    approval = session.execute(
        text("""SELECT * FROM approvals WHERE approval_id=:id"""),
        {"id": approval_id},
    ).mappings().first()
    if approval is None:
        raise LookupError("approval not found")
    if approval["status"] != "pending":
        if decision == "approve" and approval["status"] == "approved":
            return {"status": "approved", "approval_id": approval_id}
        if decision == "reject" and approval["status"] == "rejected":
            return {"status": "rejected", "approval_id": approval_id}
        raise ValueError("CONFLICTING_DECISION")

    principal = session.execute(
        text("""SELECT role,approver_tier,cost_center_scope,active
          FROM principals WHERE user_id=:u"""),
        {"u": approver_id},
    ).mappings().first()
    request = session.execute(
        text("""SELECT requester_id,cost_center_id FROM purchase_requests
          WHERE request_id=:r"""),
        {"r": approval["request_id"]},
    ).mappings().first()
    if principal is None or not principal["active"]:
        raise PermissionError("TIER_INSUFFICIENT")
    if principal["approver_tier"] < approval["required_tier"]:
        raise PermissionError("TIER_INSUFFICIENT")
    if approver_id == request["requester_id"]:
        raise PermissionError("SEPARATION_OF_DUTIES")
    scope = principal["cost_center_scope"]
    if scope != "*" and request["cost_center_id"] not in scope.split(","):
        raise PermissionError("OUT_OF_SCOPE")
    if draft_hash != approval["draft_hash"]:
        raise ValueError("STALE_DRAFT_HASH")
    if clock.now() >= __import__("datetime").datetime.fromisoformat(approval["expires_at"]):
        session.execute(
            text("UPDATE approvals SET status='expired' WHERE approval_id=:id"),
            {"id": approval_id},
        )
        session.commit()
        raise TimeoutError("EXPIRED")
    if decision == "reject" and (reason is None or len(reason.strip()) < 10):
        raise ValueError("REASON_REQUIRED")

    status = "approved" if decision == "approve" else "rejected"
    session.execute(
        text("""UPDATE approvals SET status=:status,decided_by=:by,decider_tier=:tier,
          decision_reason=:reason,decided_at=:now WHERE approval_id=:id"""),
        {"status": status, "by": approver_id, "tier": principal["approver_tier"],
         "reason": reason, "now": clock.now().isoformat(), "id": approval_id},
    )
    event = "APPROVED" if decision == "approve" else "REJECTED_BY_HUMAN"
    next_state = State.PRECOMMIT_CHECK if decision == "approve" else State.REJECTED
    transition(session, approval["request_id"], event, next_state, clock,
               "APPROVER_REJECTED" if decision == "reject" else None)
    append_audit(session, approval["request_id"], "HUMAN_DECISION", "AWAITING_APPROVAL",
                 next_state, "human", approver_id,
                 {"approval_id": approval_id, "decision": decision, "draft_hash": draft_hash},
                 clock.now().isoformat())
    session.commit()
    run_until_waiting(session, approval["request_id"], clock)
    return {"status": status, "approval_id": approval_id}


def run_until_waiting(session: Session, request_id: str, clock: Clock) -> str:
    policy = load_policy("policies/procurement_v1.yaml")
    for _ in range(30):
        run = session.execute(
            text("SELECT state FROM workflow_runs WHERE request_id=:r"),
            {"r": request_id},
        ).mappings().first()
        if run is None:
            return "NOT_FOUND"
        state = State(run["state"])
        if state in TERMINAL or state == State.AWAITING_APPROVAL:
            return state
        process_state(session, request_id, state, policy, clock)
        session.commit()
    return "FAILED"


def process_state(session: Session, request_id: str, state: State, policy, clock: Clock) -> None:
    request = session.execute(
        text("""SELECT requester_id,cost_center_id,sku,quantity,urgency,acknowledges_duplicate_of
          FROM purchase_requests WHERE request_id=:r"""),
        {"r": request_id},
    ).mappings().first()
    if request is None:
        return

    if state == State.RECEIVED:
        catalog = session.execute(
            text("SELECT 1 FROM catalog_items WHERE sku=:sku AND active=1"),
            {"sku": request["sku"]},
        ).first()
        center = session.execute(
            text("SELECT 1 FROM cost_centers WHERE cost_center_id=:cc AND active=1"),
            {"cc": request["cost_center_id"]},
        ).first()
        requester = session.execute(
            text("SELECT 1 FROM principals WHERE user_id=:u AND active=1"),
            {"u": request["requester_id"]},
        ).first()
        transition(session, request_id, "INTAKE_INVALID" if not (catalog and center and requester) else "INTAKE_VALID",
                   State.POLICY_PRECHECK if catalog and center and requester else State.REJECTED,
                   clock, None if catalog and center and requester else "INTAKE_INVALID")
    elif state == State.POLICY_PRECHECK:
        catalog = session.execute(
            text("SELECT category FROM catalog_items WHERE sku=:sku"),
            {"sku": request["sku"]},
        ).mappings().first()
        candidates = [row["supplier_id"] for row in session.execute(
            text("SELECT supplier_id FROM suppliers WHERE status='active' ORDER BY preferred_rank,supplier_id")
        ).mappings()]
        decision = precheck(catalog["category"] if catalog else "", True, True, candidates, policy)
        if decision.outcome == "allow":
            transition(session, request_id, "PRECHECK_PASS", State.SUPPLIER_VERIFICATION, clock)
        else:
            transition(session, request_id, "PRECHECK_DENY", State.REJECTED, clock,
                       "POLICY_DENY")
    elif state == State.SUPPLIER_VERIFICATION:
        suppliers = session.execute(
            text("SELECT supplier_id,hold_flag,sanctions_flag FROM suppliers WHERE status='active' ORDER BY preferred_rank,supplier_id")
        ).mappings().all()
        selected = None
        for supplier in suppliers:
            docs = session.execute(
                text("""SELECT COUNT(*) AS n FROM supplier_documents
                  WHERE supplier_id=:s AND status='verified'
                  AND (valid_to IS NULL OR valid_to>=:today)"""),
                {"s": supplier["supplier_id"], "today": clock.now().date().isoformat()},
            ).scalar()
            screen = session.execute(
                text("""SELECT result FROM sanctions_screenings WHERE supplier_id=:s
                  ORDER BY screened_at DESC LIMIT 1"""),
                {"s": supplier["supplier_id"]},
            ).scalar()
            if not supplier["hold_flag"] and not supplier["sanctions_flag"] and docs and screen == "clear":
                selected = supplier["supplier_id"]
                break
        if selected:
            transition(session, request_id, "SUPPLIER_OK", State.PRICING, clock)
            session.execute(text("CREATE TEMP TABLE IF NOT EXISTS chosen_supplier(request_id TEXT PRIMARY KEY,supplier_id TEXT)"))
            session.execute(
                text("""INSERT INTO chosen_supplier(request_id,supplier_id) VALUES (:r,:s)
                  ON CONFLICT(request_id) DO UPDATE SET supplier_id=excluded.supplier_id"""),
                {"r": request_id, "s": selected},
            )
        else:
            transition(session, request_id, "SUPPLIER_HARD_FAIL", State.REJECTED, clock,
                       "SUPPLIER_BLOCKED")
    elif state == State.PRICING:
        chosen = session.execute(
            text("SELECT supplier_id FROM chosen_supplier WHERE request_id=:r"),
            {"r": request_id},
        ).scalar()
        contract = session.execute(
            text("""SELECT contract_price_id,contract_id,currency FROM contract_prices
              WHERE supplier_id=:s AND sku=:sku AND valid_from<=:today AND valid_to>=:today"""),
            {"s": chosen, "sku": request["sku"], "today": clock.now().date().isoformat()},
        ).mappings().first()
        if contract is None:
            transition(session, request_id, "NO_PRICE", State.REJECTED, clock, "NO_CONTRACT_PRICE")
            return
        tier = session.execute(
            text("""SELECT unit_price_micro FROM price_tiers
              WHERE contract_price_id=:cp AND min_qty<=:qty
              AND (max_qty IS NULL OR max_qty>=:qty)
              ORDER BY min_qty DESC LIMIT 1"""),
            {"cp": contract["contract_price_id"], "qty": request["quantity"]},
        ).scalar()
        if tier is None:
            transition(session, request_id, "NO_PRICE", State.REJECTED, clock, "NO_CONTRACT_PRICE")
            return
        session.execute(text("CREATE TEMP TABLE IF NOT EXISTS quote_cache(request_id TEXT PRIMARY KEY,contract_id TEXT,supplier_id TEXT,currency TEXT,unit_price_micro INTEGER)"))
        session.execute(
            text("""INSERT INTO quote_cache VALUES(:r,:contract,:supplier,:currency,:price)
              ON CONFLICT(request_id) DO UPDATE SET contract_id=excluded.contract_id,
              supplier_id=excluded.supplier_id,currency=excluded.currency,
              unit_price_micro=excluded.unit_price_micro"""),
            {"r": request_id, "contract": contract["contract_id"],
             "supplier": chosen, "currency": contract["currency"], "price": tier},
        )
        transition(session, request_id, "QUOTED", State.PO_DRAFTING, clock)
    elif state == State.PO_DRAFTING:
        quote = session.execute(
            text("SELECT * FROM quote_cache WHERE request_id=:r"),
            {"r": request_id},
        ).mappings().first()
        line_total = half_up_line_total(request["quantity"], quote["unit_price_micro"])
        revision = int(session.execute(
            text("SELECT revision FROM workflow_runs WHERE request_id=:r"),
            {"r": request_id},
        ).scalar() or 0) + 1
        session.execute(text("UPDATE workflow_runs SET revision=:v WHERE request_id=:r"),
                        {"v": revision, "r": request_id})
        draft_id = new_id("DRAFT")
        canonical = json.dumps({
            "supplier": quote["supplier_id"], "currency": quote["currency"],
            "line": [request["quantity"], quote["unit_price_micro"], line_total],
        }, sort_keys=True)
        draft_hash = hashlib.sha256(canonical.encode()).hexdigest()
        session.execute(
            text("""INSERT INTO po_drafts
              (draft_id,request_id,revision,supplier_id,currency,subtotal_minor,tax_minor,total_minor,
               base_total_minor,draft_hash,citations_json,narrative,status)
              VALUES (:draft,:r,:revision,:supplier,:currency,:subtotal,0,:total,:base,:hash,'[]',NULL,'draft')"""),
            {"draft": draft_id, "r": request_id, "revision": revision,
             "supplier": quote["supplier_id"], "currency": quote["currency"],
             "subtotal": line_total, "total": line_total, "base": line_total, "hash": draft_hash},
        )
        catalog = session.execute(
            text("SELECT description,uom FROM catalog_items WHERE sku=:sku"),
            {"sku": request["sku"]},
        ).mappings().first()
        session.execute(
            text("""INSERT INTO po_draft_lines
              (draft_id,line_no,sku,description,quantity,uom,unit_price_micro,line_total_minor,quote_id)
              VALUES (:draft,1,:sku,:description,:quantity,:uom,:price,:total,:quote)"""),
            {"draft": draft_id, "sku": request["sku"],
             "description": catalog["description"], "quantity": request["quantity"],
             "uom": catalog["uom"], "price": quote["unit_price_micro"],
             "total": line_total, "quote": quote["contract_id"]},
        )
        transition(session, request_id, "DRAFT_READY", State.POLICY_FINAL, clock)
    elif state == State.POLICY_FINAL:
        draft_id = session.execute(
            text("""SELECT draft_id FROM po_drafts WHERE request_id=:r
              ORDER BY revision DESC LIMIT 1"""),
            {"r": request_id},
        ).scalar()
        draft = session.execute(
            text("SELECT base_total_minor,draft_hash FROM po_drafts WHERE draft_id=:d"),
            {"d": draft_id},
        ).mappings().first()
        period = clock.now().strftime("%Y-%m")
        budget = session.execute(
            text("""SELECT allocated_minor-reserved_minor-consumed_minor AS available
              FROM erp_budgets WHERE cost_center_id=:cc AND fiscal_period=:fp"""),
            {"cc": request["cost_center_id"], "fp": period},
        ).scalar()
        aggregate = int(draft["base_total_minor"]) + int(budget or 0) * 0
        decision = final_policy(policy, int(draft["base_total_minor"]), aggregate,
                                budget is not None and int(budget) >= int(draft["base_total_minor"]))
        session.execute(
            text("""INSERT INTO policy_decisions
              (decision_id,request_id,phase,policy_version,policy_hash,inputs_json,outcome,
               required_tier,violations_json,citations_json,evaluated_at)
              VALUES (:id,:r,'final',:pv,:ph,'{}',:outcome,:tier,:violations,:citations,:now)"""),
            {"id": new_id("PD"), "r": request_id, "pv": policy.version, "ph": policy.content_hash,
             "outcome": decision.outcome, "tier": decision.required_tier,
             "violations": json.dumps(decision.violations),
             "citations": json.dumps(decision.citations), "now": clock.now().isoformat()},
        )
        if decision.outcome == "deny":
            transition(session, request_id, "POLICY_DENIED", State.REJECTED, clock,
                       decision.violations[0] if decision.violations else "POLICY_DENY")
        elif decision.required_tier > 0:
            approval_id = new_id("APP")
            expires = clock.now() + timedelta(days=policy.approval_expiry_days)
            session.execute(
                text("""INSERT INTO approvals
                  (approval_id,request_id,draft_id,draft_hash,approved_total_minor,required_tier,status,
                   requested_at,expires_at) VALUES (:id,:r,:draft,:hash,:total,:tier,'pending',:now,:expires)"""),
                {"id": approval_id, "r": request_id, "draft": draft_id, "hash": draft["draft_hash"],
                 "total": draft["base_total_minor"], "tier": decision.required_tier,
                 "now": clock.now().isoformat(), "expires": expires.isoformat()},
            )
            session.execute(text("UPDATE po_drafts SET status='pending_approval' WHERE draft_id=:d"),
                            {"d": draft_id})
            transition(session, request_id, "APPROVAL_REQUIRED", State.AWAITING_APPROVAL, clock)
        else:
            transition(session, request_id, "AUTO_APPROVED", State.PRECOMMIT_CHECK, clock)
    elif state == State.PRECOMMIT_CHECK:
        draft_id = session.execute(
            text("""SELECT draft_id FROM po_drafts WHERE request_id=:r
              ORDER BY revision DESC LIMIT 1"""),
            {"r": request_id},
        ).scalar()
        if draft_id:
            transition(session, request_id, "READY", State.COMMITTING, clock)
    elif state == State.COMMITTING:
        commit_draft(session, request_id, clock)
