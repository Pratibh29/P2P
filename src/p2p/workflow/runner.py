import hashlib
import json
from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Literal, cast
from uuid import uuid4

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.engine import CursorResult, RowMapping
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session
from ulid import ULID

from p2p.audit.log import append_audit
from p2p.config import get_settings
from p2p.domain.clock import Clock
from p2p.domain.models import PurchaseRequestInput
from p2p.domain.states import Event, State, transition_target
from p2p.policy.engine import PolicyDecision, PolicyFacts
from p2p.policy.schema import ProcurementPolicy, load_policy
from p2p.tools.base import ToolContext
from p2p.tools.catalog import ResolveSuppliersInput
from p2p.tools.erp import CreatePOInput
from p2p.tools.po_builder import BuildDraftInput
from p2p.tools.policy import PolicyToolInput, as_policy_decision
from p2p.tools.pricing import QuoteInput
from p2p.tools.registry import build_registry
from p2p.tools.supplier import VerifySupplierInput
from p2p.workflow.locks import acquire_cost_center_lock
from p2p.workflow.machine import apply as apply_event
from p2p.workflow.steps import STEP_RESULT_KEY, STEP_STATE_KEY, StepResult, run_step

TERMINAL = {State.COMPLETED, State.REJECTED, State.EXPIRED, State.CANCELLED, State.FAILED,
            State.BLOCKED_SUPPLIER}


def new_id(prefix: str) -> str:
    return f"{prefix}-{ULID()!s}"


def invoke_tool(
    session: Session,
    request_id: str,
    policy: ProcurementPolicy,
    clock: Clock,
    tool_name: str,
    payload: BaseModel | dict[str, object],
) -> Any:
    registry = build_registry(policy)
    return registry.invoke(
        tool_name,
        ToolContext(
            request_id=request_id,
            actor="workflow.runner",
            now=clock.now(),
            session=session,
        ),
        payload,
    )


def evaluate_policy_tool(
    session: Session,
    request_id: str,
    phase: Literal["precheck", "final"],
    facts: PolicyFacts,
    policy: ProcurementPolicy,
    clock: Clock,
) -> PolicyDecision:
    result = invoke_tool(
        session,
        request_id,
        policy,
        clock,
        f"policy.{phase}",
        PolicyToolInput(
            facts=facts,
            policy_version=policy.version,
            policy_hash=policy.content_hash,
        ),
    )
    if not result.ok or result.data is None:
        code = result.error.code if result.error else "TOOL_RESULT_INVALID"
        raise RuntimeError(f"policy evaluation tool failed: {code}")
    return as_policy_decision(result.data)


def persist_policy_decision(session: Session, request_id: str, phase: str,
                            policy: ProcurementPolicy, facts: PolicyFacts,
                            decision: PolicyDecision,
                            clock: Clock, draft_hash: str | None = None) -> str:
    decision_id = new_id("PD")
    session.execute(
        text("""INSERT INTO policy_decisions
          (decision_id,request_id,phase,policy_version,policy_hash,inputs_json,draft_hash,outcome,
           required_tier,violations_json,citations_json,evaluated_at)
          VALUES (:id,:r,:phase,:pv,:ph,:inputs,:draft_hash,:outcome,:tier,:violations,:citations,:now)"""),
        {
            "id": decision_id,
            "r": request_id,
            "phase": phase,
            "pv": policy.version,
            "ph": policy.content_hash,
            "inputs": json.dumps(facts.model_dump(mode="json"), sort_keys=True),
            "draft_hash": draft_hash,
            "outcome": decision.outcome,
            "tier": decision.required_tier,
            "violations": json.dumps(
                [item.model_dump(mode="json") for item in decision.violations]
            ),
            "citations": json.dumps(
                [item.model_dump(mode="json") for item in decision.citations]
            ),
            "now": clock.now().isoformat(),
        },
    )
    return decision_id


def release_budget_commitment(session: Session, request_id: str) -> None:
    session.execute(
        text("""UPDATE budget_commitments SET status='released'
          WHERE request_id=:r AND status='reserved'"""),
        {"r": request_id},
    )


def spend_context(session: Session, request_id: str, cost_center_id: str,
                  category: str, since: str, fiscal_period: str,
                  current_total_minor: int) -> tuple[int, bool]:
    committed = int(session.execute(
        text("""SELECT COALESCE(SUM(po.base_total_minor),0)
          FROM erp_purchase_orders po
          JOIN purchase_requests pr ON pr.request_id=po.request_id
          JOIN catalog_items ci ON ci.sku=pr.sku
          WHERE po.status='open' AND pr.cost_center_id=:cc AND ci.category=:category
          AND po.created_at>=:since"""),
        {"cc": cost_center_id, "category": category, "since": since},
    ).scalar() or 0)
    in_flight = int(session.execute(
        text("""SELECT COALESCE(SUM(pd.base_total_minor),0)
          FROM workflow_runs wr
          JOIN purchase_requests pr ON pr.request_id=wr.request_id
          JOIN catalog_items ci ON ci.sku=pr.sku
          JOIN po_drafts pd ON pd.request_id=pr.request_id
            AND pd.revision=(SELECT MAX(pd2.revision) FROM po_drafts pd2
              WHERE pd2.request_id=pr.request_id)
          WHERE wr.state IN ('AWAITING_APPROVAL','PRECOMMIT_CHECK','COMMITTING')
          AND pr.request_id<>:request_id AND pr.cost_center_id=:cc
          AND ci.category=:category AND pr.created_at>=:since"""),
        {"request_id": request_id, "cc": cost_center_id,
         "category": category, "since": since},
    ).scalar() or 0)
    available = session.execute(
        text("""SELECT allocated_minor-reserved_minor-consumed_minor
          FROM erp_budgets WHERE cost_center_id=:cc AND fiscal_period=:period"""),
        {"cc": cost_center_id, "period": fiscal_period},
    ).scalar()
    existing_commitments = int(session.execute(
        text("""SELECT COALESCE(SUM(amount_minor),0) FROM budget_commitments
          WHERE cost_center_id=:cc AND fiscal_period=:period
          AND status='reserved' AND request_id<>:request_id"""),
        {"cc": cost_center_id, "period": fiscal_period, "request_id": request_id},
    ).scalar() or 0)
    aggregate = current_total_minor + committed + in_flight
    budget_available = (
        available is not None
        and int(available) - existing_commitments >= current_total_minor
    )
    return aggregate, budget_available


def supplier_is_eligible(session: Session, supplier_id: str, clock: Clock,
                          policy: ProcurementPolicy) -> bool:
    supplier = session.execute(
        text("""SELECT status,sanctions_flag,hold_flag,jurisdiction FROM suppliers
          WHERE supplier_id=:s"""),
        {"s": supplier_id},
    ).mappings().first()
    if (
        supplier is None
        or supplier["status"] != "active"
        or supplier["sanctions_flag"]
        or supplier["hold_flag"]
    ):
        return False
    required_docs = policy.required_documents.jurisdictions.get(
        supplier["jurisdiction"], policy.required_documents.default
    )
    valid_docs = {
        row["doc_type"]
        for row in session.execute(
            text("""SELECT doc_type FROM supplier_documents
              WHERE supplier_id=:s AND status='verified'
              AND (valid_from IS NULL OR valid_from<=:today)
              AND (valid_to IS NULL OR valid_to>=:today)"""),
            {"s": supplier_id, "today": clock.now().date().isoformat()},
        ).mappings()
    }
    if set(required_docs) - valid_docs:
        return False
    screen = session.execute(
        text("""SELECT result,screened_at FROM sanctions_screenings
          WHERE supplier_id=:s ORDER BY screened_at DESC LIMIT 1"""),
        {"s": supplier_id},
    ).mappings().first()
    if screen is None or screen["result"] != "clear":
        return False
    screened_at = datetime.fromisoformat(screen["screened_at"])
    now = clock.now()
    if screened_at.tzinfo is None and now.tzinfo is not None:
        screened_at = screened_at.replace(tzinfo=now.tzinfo)
    if now.tzinfo is None and screened_at.tzinfo is not None:
        now = now.replace(tzinfo=screened_at.tzinfo)
    return (
        (now - screened_at).total_seconds()
        <= policy.sanctions_screen_max_age_days * 86400
    )


def draft_needs_repricing(session: Session, request_id: str, draft_id: str,
                          clock: Clock, policy: ProcurementPolicy) -> bool:
    row = session.execute(
        text("""SELECT d.supplier_id,d.currency,l.sku,l.quantity,l.unit_price_micro,
          l.quote_id,q.status,q.expires_at,q.contract_id,q.contract_price_id,
          q.price_source_hash,q.fx_rate_to_base
          FROM po_drafts d JOIN po_draft_lines l ON l.draft_id=d.draft_id
          LEFT JOIN price_quotes q ON q.quote_id=l.quote_id
          WHERE d.draft_id=:d"""),
        {"d": draft_id},
    ).mappings().first()
    if row is None or row["quote_id"] is None or row["status"] is None:
        return True
    if row["status"] != "fresh" or datetime.fromisoformat(row["expires_at"]) <= clock.now():
        return True
    contract = session.execute(
        text("""SELECT c.contract_id,c.currency,c.valid_from,c.valid_to,
          t.min_qty,t.unit_price_micro FROM contract_prices c
          JOIN price_tiers t ON t.contract_price_id=c.contract_price_id
          WHERE c.contract_price_id=:cp AND c.supplier_id=:supplier AND c.sku=:sku
          AND t.min_qty<=:qty AND (t.max_qty IS NULL OR t.max_qty>=:qty)
          ORDER BY t.min_qty DESC LIMIT 1"""),
        {"cp": row["contract_price_id"], "supplier": row["supplier_id"],
         "sku": row["sku"], "qty": row["quantity"]},
    ).mappings().first()
    today = clock.now().date().isoformat()
    if (
        contract is None
        or contract["contract_id"] != row["contract_id"]
        or contract["currency"] != row["currency"]
        or contract["valid_from"] > today
        or contract["valid_to"] < today
        or int(contract["unit_price_micro"]) != int(row["unit_price_micro"])
    ):
        return True
    source_hash = hashlib.sha256(
        f"{row['contract_price_id']}|{row['contract_id']}|{row['sku']}|"
        f"{row['quantity']}|{contract['unit_price_micro']}".encode()
    ).hexdigest()
    if source_hash != row["price_source_hash"]:
        return True
    latest_fx = session.execute(
        text("""SELECT rate_text FROM fx_rates WHERE from_ccy=:from_ccy
          AND to_ccy=:to_ccy AND as_of<=:now ORDER BY as_of DESC LIMIT 1"""),
        {"from_ccy": row["currency"], "to_ccy": policy.base_currency,
         "now": clock.now().isoformat()},
    ).scalar()
    return (
        latest_fx is None
        or Decimal(str(latest_fx)) != Decimal(str(row["fx_rate_to_base"]))
    )


def approved_draft_authorization(session: Session, request_id: str, draft_id: str,
                                 draft_hash: str, amount_minor: int, required_tier: int,
                                 requester_id: str, clock: Clock) -> str | None:
    approval_id = session.execute(
        text("""SELECT a.approval_id FROM approvals a
          JOIN principals p ON p.user_id=a.decided_by
          WHERE a.request_id=:r AND a.draft_id=:draft AND a.draft_hash=:hash
          AND a.status='approved' AND a.expires_at>:now
          AND a.approved_total_minor>=:amount AND a.decider_tier>=:tier
          AND p.active=1 AND p.role IN ('approver','ops') AND a.decided_by<>:requester
          ORDER BY a.requested_at DESC LIMIT 1"""),
        {"r": request_id, "draft": draft_id, "hash": draft_hash,
         "amount": amount_minor, "tier": required_tier,
         "requester": requester_id, "now": clock.now().isoformat()},
    ).scalar()
    return str(approval_id) if approval_id is not None else None


def carry_forward_approval(
    session: Session,
    request_id: str,
    draft: RowMapping,
    required_tier: int,
    clock: Clock,
) -> dict[str, int | str] | None:
    previous = session.execute(
        text("""SELECT a.approval_id,a.approved_total_minor,a.decided_by,a.decider_tier,
          a.expires_at,old.base_total_minor AS old_total
          FROM approvals a JOIN po_drafts old ON old.draft_id=a.draft_id
          JOIN principals p ON p.user_id=a.decided_by
          JOIN purchase_requests pr ON pr.request_id=a.request_id
          WHERE a.request_id=:r AND a.status='approved' AND a.expires_at>:now
          AND old.draft_id<>:draft AND old.supplier_id=:supplier
          AND old.base_total_minor>=:amount AND a.approved_total_minor>=:amount
          AND a.decider_tier>=:tier AND p.active=1 AND p.role IN ('approver','ops')
          AND a.decided_by<>pr.requester_id
          ORDER BY a.requested_at DESC LIMIT 1"""),
        {"r": request_id, "now": clock.now().isoformat(), "draft": draft["draft_id"],
         "supplier": draft["supplier_id"], "amount": draft["base_total_minor"],
         "tier": required_tier},
    ).mappings().first()
    if previous is None:
        return None
    approval_id = new_id("APP")
    session.execute(
        text("""INSERT INTO approvals
          (approval_id,request_id,draft_id,draft_hash,approved_total_minor,required_tier,status,
           requested_at,expires_at,decided_by,decider_tier,decision_reason,decided_at)
          VALUES (:id,:r,:draft,:hash,:approved,:tier,'approved',:requested,:expires,
           :by,:decider_tier,'APPROVAL_CARRIED_FORWARD_DECREASE',:decided)"""),
        {"id": approval_id, "r": request_id, "draft": draft["draft_id"],
         "hash": draft["draft_hash"], "approved": previous["approved_total_minor"],
         "tier": required_tier, "requested": clock.now().isoformat(),
         "expires": previous["expires_at"], "by": previous["decided_by"],
         "decider_tier": previous["decider_tier"], "decided": clock.now().isoformat()},
    )
    return {
        "approval_id": approval_id,
        "previous_approval_id": previous["approval_id"],
        "previous_total_minor": int(previous["old_total"]),
    }


def precommit_check(
    session: Session, request_id: str, clock: Clock, policy: ProcurementPolicy
) -> None:
    request = session.execute(
        text("""SELECT requester_id,cost_center_id,sku,created_at FROM purchase_requests
          WHERE request_id=:r"""),
        {"r": request_id},
    ).mappings().first()
    draft = session.execute(
        text("""SELECT draft_id,supplier_id,base_total_minor,draft_hash
          FROM po_drafts WHERE request_id=:r ORDER BY revision DESC LIMIT 1"""),
        {"r": request_id},
    ).mappings().first()
    if request is None or draft is None:
        raise RuntimeError(f"precommit data missing for {request_id}")
    if not supplier_is_eligible(session, draft["supplier_id"], clock, policy):
        release_budget_commitment(session, request_id)
        transition(session, request_id, Event.SUPPLIER_REVOKED.value,
                   State.REJECTED, clock, "SUPPLIER_BLOCKED")
        return
    if draft_needs_repricing(session, request_id, draft["draft_id"], clock, policy):
        session.execute(
            text("UPDATE po_drafts SET status='superseded' WHERE draft_id=:d"),
            {"d": draft["draft_id"]},
        )
        session.execute(
            text("""UPDATE price_quotes SET status='superseded'
              WHERE quote_id IN (SELECT quote_id FROM po_draft_lines WHERE draft_id=:d)
              AND status='fresh'"""),
            {"d": draft["draft_id"]},
        )
        transition(session, request_id, Event.REPRICE_NEEDED.value,
                   State.PRICING, clock)
        return

    acquire_cost_center_lock(session, request["cost_center_id"])
    category = session.execute(
        text("SELECT category FROM catalog_items WHERE sku=:sku"),
        {"sku": request["sku"]},
    ).scalar()
    if category is None:
        release_budget_commitment(session, request_id)
        transition(session, request_id, Event.POLICY_DENIED.value,
                   State.REJECTED, clock, "SKU_UNKNOWN")
        return
    period = clock.now().strftime("%Y-%m")
    since = (clock.now() - timedelta(hours=policy.split_window_hours)).isoformat()
    aggregate, budget_available = spend_context(
        session, request_id, request["cost_center_id"], category,
        since, period, int(draft["base_total_minor"]),
    )
    preferred = session.execute(
        text("SELECT preferred FROM supplier_selections WHERE request_id=:r"),
        {"r": request_id},
    ).scalar()
    facts = PolicyFacts(
        phase="final",
        base_total_minor=int(draft["base_total_minor"]),
        aggregate_base_minor=aggregate,
        budget_available=budget_available,
        supplier_id=draft["supplier_id"],
        is_preferred_supplier=bool(preferred),
        draft_hash=draft["draft_hash"],
    )
    decision = evaluate_policy_tool(
        session, request_id, "final", facts, policy, clock
    )
    persist_policy_decision(
        session, request_id, "final", policy, facts, decision, clock, draft["draft_hash"]
    )
    if decision.outcome == "deny":
        release_budget_commitment(session, request_id)
        reason = decision.violations[0].rule_id if decision.violations else "POLICY_DENY"
        transition(session, request_id, Event.POLICY_DENIED.value,
                   State.REJECTED, clock, reason)
        return

    valid_approval_id = approved_draft_authorization(
        session, request_id, draft["draft_id"], draft["draft_hash"],
        int(draft["base_total_minor"]), decision.required_tier,
        request["requester_id"], clock,
    )
    if decision.required_tier > 0 and not valid_approval_id:
        session.execute(
            text("""UPDATE approvals SET status='superseded'
              WHERE request_id=:r AND status='pending'"""),
            {"r": request_id},
        )
        approval_id = new_id("APP")
        session.execute(
            text("""INSERT INTO approvals
              (approval_id,request_id,draft_id,draft_hash,approved_total_minor,required_tier,status,
               requested_at,expires_at) VALUES (:id,:r,:draft,:hash,:amount,:tier,'pending',:now,:expires)"""),
            {"id": approval_id, "r": request_id, "draft": draft["draft_id"],
             "hash": draft["draft_hash"], "amount": draft["base_total_minor"],
             "tier": decision.required_tier, "now": clock.now().isoformat(),
             "expires": (clock.now() + timedelta(days=policy.approval_expiry_days)).isoformat()},
        )
        session.execute(
            text("UPDATE po_drafts SET status='pending_approval' WHERE draft_id=:d"),
            {"d": draft["draft_id"]},
        )
        session.execute(
            text("""INSERT INTO budget_commitments
              (request_id,cost_center_id,fiscal_period,amount_minor,status,created_at)
              VALUES (:r,:cc,:period,:amount,'reserved',:now)
              ON CONFLICT(request_id) DO UPDATE SET amount_minor=excluded.amount_minor,
              fiscal_period=excluded.fiscal_period,status='reserved'"""),
            {"r": request_id, "cc": request["cost_center_id"], "period": period,
             "amount": draft["base_total_minor"], "now": clock.now().isoformat()},
        )
        transition(session, request_id, Event.REAPPROVAL_REQUIRED.value,
                   State.AWAITING_APPROVAL, clock)
        return

    session.execute(
        text("""INSERT INTO budget_commitments
          (request_id,cost_center_id,fiscal_period,amount_minor,status,created_at)
          VALUES (:r,:cc,:period,:amount,'reserved',:now)
          ON CONFLICT(request_id) DO UPDATE SET amount_minor=excluded.amount_minor,
          fiscal_period=excluded.fiscal_period,status='reserved'"""),
        {"r": request_id, "cc": request["cost_center_id"], "period": period,
         "amount": draft["base_total_minor"], "now": clock.now().isoformat()},
    )
    transition(session, request_id, Event.READY.value, State.COMMITTING, clock)


def transition(session: Session, request_id: str, event: str, to_state: State,
               clock: Clock, reason: str | None = None) -> None:
    parsed_event = Event(event)
    step_state = session.info.get(STEP_STATE_KEY)
    if step_state is not None:
        run_state = session.execute(
            text("SELECT state FROM workflow_runs WHERE request_id=:r"),
            {"r": request_id},
        ).scalar()
        if run_state != step_state:
            raise RuntimeError(
                f"workflow state changed during {step_state} handler for {request_id}"
            )
        try:
            expected = transition_target(step_state, parsed_event)
        except ValueError:
            apply_event(session, request_id, parsed_event, clock, reason)
            raise
        if expected != to_state:
            raise RuntimeError(f"state table returned {expected}, expected {to_state}")
        if STEP_RESULT_KEY in session.info:
            raise RuntimeError(f"workflow handler emitted multiple events for {step_state}")
        session.info[STEP_RESULT_KEY] = StepResult(
            event=parsed_event,
            target=expected,
            reason_code=reason,
        )
        return
    actual_state = apply_event(session, request_id, parsed_event, clock, reason)
    if actual_state != to_state:
        raise RuntimeError(f"state table returned {actual_state}, expected {to_state}")


def submit(
    session: Session,
    submission_key: str,
    request: PurchaseRequestInput,
    clock: Clock,
) -> tuple[str, bool]:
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
    try:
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
        policy = load_policy(get_settings().policy_path)
        session.execute(
            text("""INSERT INTO workflow_runs
              (request_id,state,reason_code,version,policy_version,revision,attempt,
               created_at,updated_at) VALUES (:r,'RECEIVED',NULL,0,:policy,0,0,:now,:now)"""),
            {"r": request_id, "policy": policy.version, "now": clock.now().isoformat()},
        )
        append_audit(session, request_id, "TRANSITION", None, "RECEIVED", "system",
                     "workflow.runner",
                     {"event": Event.SUBMIT, "submission_key": submission_key},
                     clock.now().isoformat())
        session.commit()
    except IntegrityError:
        session.rollback()
        existing = session.execute(
            text("SELECT request_id FROM purchase_requests WHERE submission_key=:key"),
            {"key": submission_key},
        ).scalar()
        if existing is None:
            raise
        return str(existing), True
    run_until_waiting(session, request_id, clock)
    return request_id, False


def commit_draft(
    session: Session, request_id: str, clock: Clock, policy: ProcurementPolicy
) -> None:
    request = session.execute(
        text("SELECT requester_id,cost_center_id FROM purchase_requests WHERE request_id=:r"),
        {"r": request_id},
    ).mappings().first()
    draft = session.execute(
        text("""SELECT draft_id,draft_hash,base_total_minor FROM po_drafts WHERE request_id=:r
          ORDER BY revision DESC LIMIT 1"""),
        {"r": request_id},
    ).mappings().first()
    if request is None or draft is None:
        raise RuntimeError(f"commit data missing for {request_id}")
    final_decision = session.execute(
        text("""SELECT decision_id,outcome,required_tier FROM policy_decisions
          WHERE request_id=:r AND phase='final' AND draft_hash=:hash
          ORDER BY evaluated_at DESC LIMIT 1"""),
        {"r": request_id, "hash": draft["draft_hash"]},
    ).mappings().first()
    if final_decision is None:
        raise RuntimeError(f"final policy decision missing for request {request_id}")
    approval_id = approved_draft_authorization(
        session, request_id, draft["draft_id"], draft["draft_hash"],
        int(draft["base_total_minor"]), int(final_decision["required_tier"]),
        request["requester_id"], clock,
    )
    if approval_id:
        authorization_kind = "human"
        authorization_ref = approval_id
    elif final_decision["outcome"] == "allow" and int(final_decision["required_tier"]) == 0:
        authorization_kind = "auto"
        authorization_ref = final_decision["decision_id"]
    else:
        raise RuntimeError(f"valid approval missing for request {request_id}")
    period = clock.now().strftime("%Y-%m")
    session.commit()
    try:
        result = invoke_tool(
            session, request_id, policy, clock,
            "erp.create_po",
            CreatePOInput(
                request_id=request_id,
                draft_id=draft["draft_id"],
                cost_center_id=request["cost_center_id"],
                fiscal_period=period,
                authorization_kind=authorization_kind,
                authorization_ref=authorization_ref,
            ),
        )
    except OperationalError as exc:
        attempt = int(session.execute(
            text("SELECT attempt FROM workflow_runs WHERE request_id=:r"),
            {"r": request_id},
        ).scalar() or 0) + 1
        session.execute(
            text("""UPDATE workflow_runs SET attempt=:attempt,wake_at=:wake
              WHERE request_id=:r"""),
            {"attempt": attempt,
             "wake": (clock.now() + timedelta(seconds=min(2 ** attempt, 60))).isoformat(),
             "r": request_id},
        )
        if attempt >= 3:
            release_budget_commitment(session, request_id)
            transition(session, request_id, Event.ERP_UNAVAILABLE.value,
                       State.FAILED, clock, "ERP_UNAVAILABLE")
        else:
            transition(session, request_id, Event.ERP_TRANSIENT.value,
                       State.COMMITTING, clock, str(exc))
        return
    if not result.ok or result.data is None:
        error = result.error
        if error is None:
            raise RuntimeError("ERP tool returned neither data nor an error")
        if error.code == "BUDGET_INSUFFICIENT":
            release_budget_commitment(session, request_id)
            transition(session, request_id, Event.BUDGET_INSUFFICIENT.value,
                       State.REJECTED, clock, "BUDGET_EXCEEDED")
            return
        if error.retryable:
            attempt = int(session.execute(
                text("SELECT attempt FROM workflow_runs WHERE request_id=:r"),
                {"r": request_id},
            ).scalar() or 0) + 1
            session.execute(
                text("""UPDATE workflow_runs SET attempt=:attempt,wake_at=:wake
                  WHERE request_id=:r"""),
                {"attempt": attempt,
                 "wake": (clock.now() + timedelta(seconds=min(2 ** attempt, 60))).isoformat(),
                 "r": request_id},
            )
            if attempt >= 3:
                release_budget_commitment(session, request_id)
                transition(session, request_id, Event.ERP_UNAVAILABLE.value,
                           State.FAILED, clock, "ERP_UNAVAILABLE")
            else:
                transition(session, request_id, Event.ERP_TRANSIENT.value,
                           State.COMMITTING, clock, error.code)
            return
        transition(session, request_id, Event.ERP_REJECTED.value,
                   State.REJECTED, clock, error.code)
        return
    session.execute(
        text("""UPDATE budget_commitments SET status='consumed'
          WHERE request_id=:r AND status='reserved'"""),
        {"r": request_id},
    )
    session.execute(
        text("UPDATE po_drafts SET status='committed' WHERE draft_id=:d"),
        {"d": draft["draft_id"]},
    )
    transition(session, request_id,
               Event.ERP_REPLAYED.value if result.data.replayed else Event.ERP_OK.value,
               State.COMPLETED, clock)


def decide_approval(session: Session, approval_id: str, approver_id: str,
                    decision: str, reason: str | None, draft_hash: str,
                    clock: Clock) -> dict[str, str]:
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
    if request is None:
        raise LookupError("request not found")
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
    if clock.now() >= datetime.fromisoformat(approval["expires_at"]):
        session.execute(
            text("UPDATE approvals SET status='expired' WHERE approval_id=:id"),
            {"id": approval_id},
        )
        release_budget_commitment(session, approval["request_id"])
        transition(session, approval["request_id"], "APPROVAL_EXPIRED",
                   State.EXPIRED, clock, "APPROVAL_EXPIRED")
        session.commit()
        raise TimeoutError("EXPIRED")
    if decision == "reject" and (reason is None or len(reason.strip()) < 10):
        raise ValueError("REASON_REQUIRED")

    status = "approved" if decision == "approve" else "rejected"
    updated = cast(CursorResult[Any], session.execute(
        text("""UPDATE approvals SET status=:status,decided_by=:by,decider_tier=:tier,
          decision_reason=:reason,decided_at=:now
          WHERE approval_id=:id AND status='pending'"""),
        {"status": status, "by": approver_id, "tier": principal["approver_tier"],
         "reason": reason, "now": clock.now().isoformat(), "id": approval_id},
    ))
    if updated.rowcount != 1:
        session.rollback()
        current_status = session.execute(
            text("SELECT status FROM approvals WHERE approval_id=:id"),
            {"id": approval_id},
        ).scalar()
        if current_status == status:
            return {"status": status, "approval_id": approval_id}
        raise ValueError("CONFLICTING_DECISION")

    event = "APPROVED" if decision == "approve" else "REJECTED_BY_HUMAN"
    next_state = State.PRECOMMIT_CHECK if decision == "approve" else State.REJECTED
    if decision == "reject":
        release_budget_commitment(session, approval["request_id"])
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
    policy = load_policy(get_settings().policy_path)
    worker_id = f"worker-{uuid4()}"
    now = clock.now().isoformat()
    lease_until = (clock.now() + timedelta(seconds=30)).isoformat()
    claimed = cast(CursorResult[Any], session.execute(
        text("""UPDATE workflow_runs SET lease_owner=:owner,lease_until=:until
          WHERE request_id=:r AND state NOT IN
            ('AWAITING_APPROVAL','BLOCKED_SUPPLIER','COMPLETED','REJECTED',
             'EXPIRED','CANCELLED','FAILED')
          AND (lease_until IS NULL OR lease_until<=:now OR lease_owner=:owner)"""),
        {"owner": worker_id, "until": lease_until, "r": request_id, "now": now},
    ))
    session.commit()
    if claimed.rowcount != 1:
        state = session.execute(
            text("SELECT state FROM workflow_runs WHERE request_id=:r"),
            {"r": request_id},
        ).scalar()
        return str(state) if state else "NOT_FOUND"

    try:
        for _ in range(30):
            run = session.execute(
                text("SELECT state,wake_at FROM workflow_runs WHERE request_id=:r AND lease_owner=:owner"),
                {"r": request_id, "owner": worker_id},
            ).mappings().first()
            if run is None:
                raise RuntimeError(f"worker lease lost for {request_id}")
            state = State(run["state"])
            if state in TERMINAL or state == State.AWAITING_APPROVAL:
                return state
            if (state == State.COMMITTING and run["wake_at"]
                    and datetime.fromisoformat(run["wake_at"]) > clock.now()):
                return state
            step_result = run_step(
                session, request_id, state, policy, clock, process_state
            )
            actual_state = apply_event(
                session, request_id, step_result.event, clock, step_result.reason_code
            )
            if actual_state != step_result.target:
                raise RuntimeError(
                    f"step returned target {step_result.target}, state machine applied {actual_state}"
                )
            session.execute(
                text("""UPDATE workflow_runs SET lease_until=:until
                  WHERE request_id=:r AND lease_owner=:owner"""),
                {"until": (clock.now() + timedelta(seconds=30)).isoformat(),
                 "r": request_id, "owner": worker_id},
            )
            session.commit()
        raise RuntimeError(f"workflow exceeded the step limit for {request_id}")
    finally:
        session.rollback()
        session.execute(
            text("""UPDATE workflow_runs SET lease_owner=NULL,lease_until=NULL
              WHERE request_id=:r AND lease_owner=:owner"""),
            {"r": request_id, "owner": worker_id},
        )
        session.commit()


def sweep_workflows(session: Session, clock: Clock) -> dict[str, int]:
    now = clock.now().isoformat()
    expired_rows = session.execute(
        text("""SELECT a.approval_id,a.request_id FROM approvals a
          JOIN workflow_runs wr ON wr.request_id=a.request_id
          WHERE a.status='pending' AND a.expires_at<=:now
          AND wr.state='AWAITING_APPROVAL'"""),
        {"now": now},
    ).mappings().all()
    for approval in expired_rows:
        session.execute(
            text("UPDATE approvals SET status='expired' WHERE approval_id=:id"),
            {"id": approval["approval_id"]},
        )
        release_budget_commitment(session, approval["request_id"])
        transition(session, approval["request_id"], Event.APPROVAL_EXPIRED.value,
                   State.EXPIRED, clock, "APPROVAL_EXPIRED")
    session.commit()

    expired_supplier_rows = session.execute(
        text("""SELECT request_id FROM workflow_runs
          WHERE state='BLOCKED_SUPPLIER' AND wake_at<=:now"""),
        {"now": now},
    ).scalars().all()
    for request_id in expired_supplier_rows:
        transition(session, request_id, Event.APPROVAL_EXPIRED.value,
                   State.EXPIRED, clock, "SUPPLIER_REMEDIATION_TIMEOUT")
    session.commit()

    due_commits = session.execute(
        text("""SELECT request_id FROM workflow_runs
          WHERE state='COMMITTING' AND (wake_at IS NULL OR wake_at<=:now)
          AND (lease_until IS NULL OR lease_until<=:now)"""),
        {"now": now},
    ).scalars().all()
    session.commit()
    for request_id in due_commits:
        run_until_waiting(session, request_id, clock)
    return {
        "expired_approvals": len(expired_rows),
        "expired_supplier_remediations": len(expired_supplier_rows),
        "retried_commits": len(due_commits),
    }


def reverify_supplier_requests(
    session: Session, supplier_id: str, clock: Clock
) -> list[dict[str, str]]:
    request_ids = session.execute(
        text("""SELECT DISTINCT wr.request_id FROM workflow_runs wr
          JOIN purchase_requests pr ON pr.request_id=wr.request_id
          JOIN contract_prices cp ON cp.sku=pr.sku AND cp.supplier_id=:supplier
          WHERE wr.state='BLOCKED_SUPPLIER'"""),
        {"supplier": supplier_id},
    ).scalars().all()
    results: list[dict[str, str]] = []
    for request_id in request_ids:
        session.execute(
            text("UPDATE workflow_runs SET wake_at=NULL WHERE request_id=:r"),
            {"r": request_id},
        )
        transition(session, request_id, Event.SUPPLIER_UPDATED.value,
                   State.SUPPLIER_VERIFICATION, clock)
        session.commit()
        results.append({"request_id": request_id,
                        "state": run_until_waiting(session, request_id, clock)})
    return results


RequestData = RowMapping
type StateHandler = Callable[
    [Session, str, RequestData, ProcurementPolicy, Clock], None
]


def _process_received(
    session: Session,
    request_id: str,
    request: RequestData,
    policy: ProcurementPolicy,
    clock: Clock,
) -> None:
    del policy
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
    valid = bool(catalog and center and requester)
    reason = "INTAKE_INVALID" if catalog else "SKU_UNKNOWN"
    transition(
        session,
        request_id,
        "INTAKE_VALID" if valid else "INTAKE_INVALID",
        State.POLICY_PRECHECK if valid else State.REJECTED,
        clock,
        None if valid else reason,
    )


def _process_policy_precheck(
    session: Session,
    request_id: str,
    request: RequestData,
    policy: ProcurementPolicy,
    clock: Clock,
) -> None:
    catalog_result = invoke_tool(
        session, request_id, policy, clock,
        "catalog.resolve_suppliers", ResolveSuppliersInput(sku=request["sku"]),
    )
    if not catalog_result.ok or catalog_result.data is None:
        code = (
            catalog_result.error.code
            if catalog_result.error else "TOOL_RESULT_INVALID"
        )
        raise RuntimeError(f"catalog resolution failed: {code}")

    principal_active = bool(session.execute(
        text("SELECT active FROM principals WHERE user_id=:u"),
        {"u": request["requester_id"]},
    ).scalar())
    cost_center_active = bool(session.execute(
        text("SELECT active FROM cost_centers WHERE cost_center_id=:cc"),
        {"cc": request["cost_center_id"]},
    ).scalar())
    fingerprint = session.execute(
        text("SELECT dedupe_fingerprint FROM purchase_requests WHERE request_id=:r"),
        {"r": request_id},
    ).scalar()
    duplicate_since = (
        clock.now() - timedelta(hours=policy.duplicate_window_hours)
    ).isoformat()
    duplicate_request_id = session.execute(
        text("""SELECT request_id FROM purchase_requests
          WHERE dedupe_fingerprint=:fp AND request_id<>:r AND created_at>=:since
          ORDER BY created_at DESC LIMIT 1"""),
        {"fp": fingerprint, "r": request_id, "since": duplicate_since},
    ).scalar()
    facts = PolicyFacts(
        phase="precheck",
        category=catalog_result.data.category,
        requester_active=principal_active,
        cost_center_active=cost_center_active,
        candidate_supplier_ids=tuple(catalog_result.data.candidate_supplier_ids),
        duplicate_request_id=duplicate_request_id,
        acknowledges_duplicate_of=request["acknowledges_duplicate_of"],
    )
    decision = evaluate_policy_tool(
        session, request_id, "precheck", facts, policy, clock
    )
    persist_policy_decision(
        session, request_id, "precheck", policy, facts, decision, clock
    )
    if decision.outcome == "allow":
        transition(session, request_id, "PRECHECK_PASS", State.SUPPLIER_VERIFICATION, clock)
        return

    reason = decision.violations[0].rule_id
    if reason == "DUP-001":
        reason = "DUPLICATE"
    elif reason == "CAT-001":
        reason = "SKU_UNKNOWN"
    transition(session, request_id, "PRECHECK_DENY", State.REJECTED, clock, reason)


def _process_supplier_verification(
    session: Session,
    request_id: str,
    request: RequestData,
    policy: ProcurementPolicy,
    clock: Clock,
) -> None:
    suppliers = session.execute(
        text("""SELECT s.supplier_id,s.hold_flag,s.hold_reason,s.sanctions_flag,
          s.jurisdiction,s.preferred_rank FROM suppliers s
          JOIN contract_prices c ON c.supplier_id=s.supplier_id
          WHERE s.status='active' AND c.sku=:sku
          ORDER BY s.preferred_rank,s.supplier_id"""),
        {"sku": request["sku"]},
    ).mappings().all()
    if not policy.allow_non_preferred_fallback:
        suppliers = [
            supplier for supplier in suppliers if supplier["preferred_rank"] == 1
        ]

    selected: str | None = None
    remediation_needed = False
    selected_evidence: list[dict[str, object]] = []
    for supplier in suppliers:
        verification = invoke_tool(
            session, request_id, policy, clock, "supplier.verify",
            VerifySupplierInput(
                supplier_id=supplier["supplier_id"],
                verification_revision=int(request["workflow_version"]),
            ),
        )
        if not verification.ok or verification.data is None:
            code = (
                verification.error.code
                if verification.error else "TOOL_RESULT_INVALID"
            )
            raise RuntimeError(f"supplier verification failed: {code}")
        if verification.data.verdict == "FAIL_REMEDIABLE":
            remediation_needed = True
            continue
        if verification.data.verdict == "PASS":
            selected = str(supplier["supplier_id"])
            selected_evidence = [
                item.model_dump(mode="json") for item in verification.data.checks
            ]
            break

    if selected:
        preferred = next(
            supplier["preferred_rank"] == 1
            for supplier in suppliers
            if supplier["supplier_id"] == selected
        )
        session.execute(
            text("""INSERT INTO supplier_selections
              (request_id,supplier_id,preferred,evidence_json,selected_at)
              VALUES (:r,:s,:preferred,:evidence,:now)
              ON CONFLICT(request_id) DO UPDATE SET supplier_id=excluded.supplier_id,
              preferred=excluded.preferred,evidence_json=excluded.evidence_json,
              selected_at=excluded.selected_at"""),
            {"r": request_id, "s": selected, "preferred": int(preferred),
             "evidence": json.dumps(selected_evidence, sort_keys=True),
             "now": clock.now().isoformat()},
        )
        transition(session, request_id, "SUPPLIER_OK", State.PRICING, clock)
    elif remediation_needed:
        wake_at = (
            clock.now() + timedelta(days=policy.supplier_remediation_days)
        ).isoformat()
        session.execute(
            text("UPDATE workflow_runs SET wake_at=:wake WHERE request_id=:r"),
            {"wake": wake_at, "r": request_id},
        )
        transition(
            session, request_id, "SUPPLIER_REMEDIABLE",
            State.BLOCKED_SUPPLIER, clock, "SUPPLIER_DOCS_PENDING",
        )
    else:
        transition(
            session, request_id, "SUPPLIER_HARD_FAIL",
            State.REJECTED, clock, "SUPPLIER_BLOCKED",
        )


def _process_pricing(
    session: Session,
    request_id: str,
    request: RequestData,
    policy: ProcurementPolicy,
    clock: Clock,
) -> None:
    chosen = session.execute(
        text("SELECT supplier_id FROM supplier_selections WHERE request_id=:r"),
        {"r": request_id},
    ).scalar()
    quote_revision = int(session.execute(
        text("SELECT COUNT(*) FROM price_quotes WHERE request_id=:r"),
        {"r": request_id},
    ).scalar_one()) + 1
    quote = invoke_tool(
        session, request_id, policy, clock, "pricing.quote",
        QuoteInput(
            request_id=request_id,
            supplier_id=str(chosen),
            sku=request["sku"],
            quantity=int(request["quantity"]),
            quote_revision=quote_revision,
        ),
    )
    if not quote.ok or quote.data is None:
        code = quote.error.code if quote.error else "TOOL_RESULT_INVALID"
        reason = (
            "CURRENCY_UNSUPPORTED"
            if code == "CURRENCY_UNSUPPORTED" else "NO_CONTRACT_PRICE"
        )
        transition(session, request_id, Event.NO_PRICE.value, State.REJECTED, clock, reason)
        return
    transition(session, request_id, "QUOTED", State.PO_DRAFTING, clock)


def _process_po_drafting(
    session: Session,
    request_id: str,
    request: RequestData,
    policy: ProcurementPolicy,
    clock: Clock,
) -> None:
    quote_id = session.execute(
        text("""SELECT quote_id FROM price_quotes WHERE request_id=:r
          AND status='fresh' ORDER BY issued_at DESC LIMIT 1"""),
        {"r": request_id},
    ).scalar()
    if quote_id is None:
        raise RuntimeError(f"fresh quote missing for request {request_id}")
    draft = invoke_tool(
        session, request_id, policy, clock, "po.build_draft",
        BuildDraftInput(
            request_id=request_id,
            sku=request["sku"],
            quantity=int(request["quantity"]),
            quote_id=str(quote_id),
        ),
    )
    if not draft.ok or draft.data is None:
        code = draft.error.code if draft.error else "TOOL_RESULT_INVALID"
        raise RuntimeError(f"PO draft tool failed: {code}")
    transition(session, request_id, "DRAFT_READY", State.POLICY_FINAL, clock)


def _reserve_budget(
    session: Session,
    request_id: str,
    cost_center_id: str,
    period: str,
    amount_minor: int,
    clock: Clock,
) -> None:
    session.execute(
        text("""INSERT INTO budget_commitments
          (request_id,cost_center_id,fiscal_period,amount_minor,status,created_at)
          VALUES (:r,:cc,:period,:amount,'reserved',:now)
          ON CONFLICT(request_id) DO UPDATE SET amount_minor=excluded.amount_minor,
          status='reserved'"""),
        {"r": request_id, "cc": cost_center_id, "period": period,
         "amount": amount_minor, "now": clock.now().isoformat()},
    )


def _process_policy_final(
    session: Session,
    request_id: str,
    request: RequestData,
    policy: ProcurementPolicy,
    clock: Clock,
) -> None:
    cost_center_id = str(request["cost_center_id"])
    acquire_cost_center_lock(session, cost_center_id)
    draft_id = session.execute(
        text("""SELECT draft_id FROM po_drafts WHERE request_id=:r
          ORDER BY revision DESC LIMIT 1"""),
        {"r": request_id},
    ).scalar()
    draft = session.execute(
        text("""SELECT draft_id,base_total_minor,draft_hash,supplier_id,citations_json
          FROM po_drafts WHERE draft_id=:d"""),
        {"d": draft_id},
    ).mappings().first()
    if draft is None:
        raise RuntimeError(f"draft missing for request {request_id}")
    catalog = session.execute(
        text("SELECT category FROM catalog_items WHERE sku=:sku"),
        {"sku": request["sku"]},
    ).scalar()
    if catalog is None:
        raise RuntimeError(f"catalog category missing for request {request_id}")

    period = clock.now().strftime("%Y-%m")
    since = (clock.now() - timedelta(hours=policy.split_window_hours)).isoformat()
    aggregate, budget_available = spend_context(
        session, request_id, cost_center_id, str(catalog), since, period,
        int(draft["base_total_minor"]),
    )
    selection = session.execute(
        text("SELECT preferred FROM supplier_selections WHERE request_id=:r"),
        {"r": request_id},
    ).scalar()
    facts = PolicyFacts(
        phase="final",
        base_total_minor=int(draft["base_total_minor"]),
        aggregate_base_minor=aggregate,
        budget_available=budget_available,
        supplier_id=draft["supplier_id"],
        is_preferred_supplier=bool(selection),
        draft_hash=draft["draft_hash"],
    )
    decision = evaluate_policy_tool(session, request_id, "final", facts, policy, clock)
    persist_policy_decision(
        session, request_id, "final", policy, facts, decision,
        clock, draft["draft_hash"],
    )
    citations = json.loads(draft["citations_json"])
    citations.extend(item.model_dump(mode="json") for item in decision.citations)
    session.execute(
        text("UPDATE po_drafts SET citations_json=:citations WHERE draft_id=:draft"),
        {"citations": json.dumps(citations, sort_keys=True), "draft": draft_id},
    )

    if decision.outcome == "deny":
        reason = (
            decision.violations[0].rule_id
            if decision.violations else "POLICY_DENY"
        )
        if reason == "THR-001":
            reason = "OVER_HARD_CAP"
        elif reason == "BUD-001":
            reason = "BUDGET_EXCEEDED"
        release_budget_commitment(session, request_id)
        transition(session, request_id, "POLICY_DENIED", State.REJECTED, clock, reason)
        return

    amount_minor = int(draft["base_total_minor"])
    if decision.required_tier > 0:
        carried = carry_forward_approval(
            session, request_id, draft, decision.required_tier, clock
        )
        _reserve_budget(
            session, request_id, cost_center_id, period, amount_minor, clock
        )
        if carried:
            session.execute(
                text("UPDATE po_drafts SET status='approved' WHERE draft_id=:d"),
                {"d": draft_id},
            )
            transition(
                session, request_id, Event.APPROVAL_CARRIED_FORWARD.value,
                State.PRECOMMIT_CHECK, clock,
            )
            append_audit(
                session, request_id, "APPROVAL_CARRIED_FORWARD", "POLICY_FINAL",
                "PRECOMMIT_CHECK", "system", "workflow.policy",
                {"approval_id": carried["approval_id"],
                 "previous_approval_id": carried["previous_approval_id"],
                 "previous_total_minor": carried["previous_total_minor"],
                 "new_total_minor": amount_minor},
                clock.now().isoformat(),
            )
            return

        approval_id = new_id("APP")
        expires = clock.now() + timedelta(days=policy.approval_expiry_days)
        session.execute(
            text("""INSERT INTO approvals
              (approval_id,request_id,draft_id,draft_hash,approved_total_minor,required_tier,status,
               requested_at,expires_at) VALUES (:id,:r,:draft,:hash,:total,:tier,'pending',:now,:expires)"""),
            {"id": approval_id, "r": request_id, "draft": draft_id,
             "hash": draft["draft_hash"], "total": amount_minor,
             "tier": decision.required_tier, "now": clock.now().isoformat(),
             "expires": expires.isoformat()},
        )
        session.execute(
            text("UPDATE po_drafts SET status='pending_approval' WHERE draft_id=:d"),
            {"d": draft_id},
        )
        transition(session, request_id, "APPROVAL_REQUIRED", State.AWAITING_APPROVAL, clock)
        return

    _reserve_budget(session, request_id, cost_center_id, period, amount_minor, clock)
    transition(session, request_id, "AUTO_APPROVED", State.PRECOMMIT_CHECK, clock)


def _process_precommit_check(
    session: Session,
    request_id: str,
    request: RequestData,
    policy: ProcurementPolicy,
    clock: Clock,
) -> None:
    del request
    precommit_check(session, request_id, clock, policy)


def _process_committing(
    session: Session,
    request_id: str,
    request: RequestData,
    policy: ProcurementPolicy,
    clock: Clock,
) -> None:
    del request
    commit_draft(session, request_id, clock, policy)


_STATE_HANDLERS: dict[State, StateHandler] = {
    State.RECEIVED: _process_received,
    State.POLICY_PRECHECK: _process_policy_precheck,
    State.SUPPLIER_VERIFICATION: _process_supplier_verification,
    State.PRICING: _process_pricing,
    State.PO_DRAFTING: _process_po_drafting,
    State.POLICY_FINAL: _process_policy_final,
    State.PRECOMMIT_CHECK: _process_precommit_check,
    State.COMMITTING: _process_committing,
}


def process_state(
    session: Session, request_id: str, state: State, policy: ProcurementPolicy, clock: Clock
) -> None:
    request = session.execute(
        text("""SELECT pr.requester_id,pr.cost_center_id,pr.sku,pr.quantity,pr.urgency,
          pr.acknowledges_duplicate_of,wr.version AS workflow_version
          FROM purchase_requests pr JOIN workflow_runs wr USING(request_id)
          WHERE pr.request_id=:r"""),
        {"r": request_id},
    ).mappings().first()
    if request is None:
        raise LookupError(f"request not found: {request_id}")
    try:
        handler = _STATE_HANDLERS[state]
    except KeyError as exc:
        raise ValueError(f"state has no workflow handler: {state}") from exc
    handler(session, request_id, request, policy, clock)
