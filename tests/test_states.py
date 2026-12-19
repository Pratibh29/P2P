import pytest

from p2p.domain.states import Event, State, transition_target


def test_state_table_has_only_declared_transitions() -> None:
    assert transition_target(State.RECEIVED, Event.INTAKE_VALID) == State.POLICY_PRECHECK
    with pytest.raises(ValueError, match="illegal workflow transition"):
        transition_target(State.COMPLETED, Event.APPROVED)
