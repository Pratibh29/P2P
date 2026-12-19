from collections.abc import Callable, Mapping
from dataclasses import dataclass

from sqlalchemy.orm import Session

from p2p.domain.clock import Clock
from p2p.domain.states import Event, State
from p2p.policy.schema import ProcurementPolicy

type StepLogic = Callable[[Session, str, State, ProcurementPolicy, Clock], None]
STEP_RESULT_KEY = "workflow_step_result"
STEP_STATE_KEY = "workflow_step_state"


@dataclass(frozen=True)
class StepResult:
    event: Event
    target: State
    reason_code: str | None = None
    outputs: Mapping[str, str] | None = None


def _run(
    state: State,
    session: Session,
    request_id: str,
    policy: ProcurementPolicy,
    clock: Clock,
    logic: StepLogic,
) -> StepResult:
    session.info[STEP_STATE_KEY] = state
    session.info.pop(STEP_RESULT_KEY, None)
    try:
        logic(session, request_id, state, policy, clock)
        result = session.info.pop(STEP_RESULT_KEY, None)
        if not isinstance(result, StepResult):
            raise TypeError(f"workflow handler for {state} did not return an event")
        return result
    finally:
        session.info.pop(STEP_STATE_KEY, None)
        session.info.pop(STEP_RESULT_KEY, None)


def handle_received(session: Session, request_id: str, policy: ProcurementPolicy,
                    clock: Clock, logic: StepLogic) -> StepResult:
    return _run(State.RECEIVED, session, request_id, policy, clock, logic)


def handle_policy_precheck(session: Session, request_id: str, policy: ProcurementPolicy,
                           clock: Clock, logic: StepLogic) -> StepResult:
    return _run(State.POLICY_PRECHECK, session, request_id, policy, clock, logic)


def handle_supplier_verification(session: Session, request_id: str,
                                 policy: ProcurementPolicy, clock: Clock,
                                 logic: StepLogic) -> StepResult:
    return _run(State.SUPPLIER_VERIFICATION, session, request_id, policy, clock, logic)


def handle_pricing(session: Session, request_id: str, policy: ProcurementPolicy,
                   clock: Clock, logic: StepLogic) -> StepResult:
    return _run(State.PRICING, session, request_id, policy, clock, logic)


def handle_po_drafting(session: Session, request_id: str, policy: ProcurementPolicy,
                       clock: Clock, logic: StepLogic) -> StepResult:
    return _run(State.PO_DRAFTING, session, request_id, policy, clock, logic)


def handle_policy_final(session: Session, request_id: str, policy: ProcurementPolicy,
                        clock: Clock, logic: StepLogic) -> StepResult:
    return _run(State.POLICY_FINAL, session, request_id, policy, clock, logic)


def handle_precommit_check(session: Session, request_id: str,
                           policy: ProcurementPolicy, clock: Clock,
                           logic: StepLogic) -> StepResult:
    return _run(State.PRECOMMIT_CHECK, session, request_id, policy, clock, logic)


def handle_committing(session: Session, request_id: str, policy: ProcurementPolicy,
                      clock: Clock, logic: StepLogic) -> StepResult:
    return _run(State.COMMITTING, session, request_id, policy, clock, logic)


_HANDLERS = {
    State.RECEIVED: handle_received,
    State.POLICY_PRECHECK: handle_policy_precheck,
    State.SUPPLIER_VERIFICATION: handle_supplier_verification,
    State.PRICING: handle_pricing,
    State.PO_DRAFTING: handle_po_drafting,
    State.POLICY_FINAL: handle_policy_final,
    State.PRECOMMIT_CHECK: handle_precommit_check,
    State.COMMITTING: handle_committing,
}


def run_step(
    session: Session,
    request_id: str,
    state: State,
    policy: ProcurementPolicy,
    clock: Clock,
    logic: StepLogic,
) -> StepResult:
    try:
        handler = _HANDLERS[state]
    except KeyError as exc:
        raise ValueError(f"state has no workflow handler: {state}") from exc
    result = handler(session, request_id, policy, clock, logic)
    return result
