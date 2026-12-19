import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from evals.oracle import assert_global_invariants
from evals.runner import MutableClock, run_scenario
from p2p.api.deps import get_clock
from p2p.db.schema import init_db
from p2p.db.seed import seed
from p2p.db.session import get_session
from p2p.domain.clock import Clock
from p2p.main import app

_SCENARIO_FILE = Path(__file__).resolve().parents[1] / "evals" / "scenarios.yaml"
_SCENARIOS = yaml.safe_load(_SCENARIO_FILE.read_text(encoding="utf-8"))["scenarios"]


@pytest.fixture
def eval_environment():
    clock = MutableClock(datetime(2026, 12, 19, 9, 0, tzinfo=UTC))
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    init_db(engine)
    with Session(engine) as session:
        seed(session, Clock(now_value=clock.now()))

    previous_overrides = app.dependency_overrides.copy()

    def session_override():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = session_override
    app.dependency_overrides[get_clock] = lambda: clock
    try:
        with TestClient(app, headers={"X-Principal-ID": "u_alice"}) as client:
            yield client, engine, clock
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous_overrides)
        engine.dispose()


@pytest.mark.parametrize("scenario", _SCENARIOS, ids=lambda item: item["id"])
def test_yaml_scenario_oracles_and_global_invariants(scenario, eval_environment) -> None:
    client, engine, clock = eval_environment
    with Session(engine) as session:
        result = run_scenario(scenario, client, session, clock)
        expected_requests = scenario.get("expect", {}).get("requests", {})
        for alias, expected in expected_requests.items():
            observed = result[alias]
            assert observed["status_code"] == expected.get("status_code", 200)
            if "state" in expected:
                assert observed["details"]["state"] == expected["state"], observed
            if "reason" in expected:
                assert observed["details"]["reason_code"] == expected["reason"]
            if "replayed" in expected:
                assert observed["replay"]["replayed"] is expected["replayed"]

        assert_global_invariants(
            session,
            [request["request_id"] for request in result.values()
             if isinstance(request.get("request_id"), str)],
        )


def test_policy_final_counts_awaiting_approval_siblings(eval_environment) -> None:
    client, engine, _ = eval_environment
    first = client.post(
        "/requests",
        headers={"Idempotency-Key": "in-flight-split-a"},
        json={
            "cost_center": "CC-100",
            "sku": "LAP-14",
            "quantity": 210,
            "urgency": "normal",
        },
    ).json()
    second = client.post(
        "/requests",
        headers={"Idempotency-Key": "in-flight-split-b"},
        json={
            "cost_center": "CC-100",
            "sku": "LAP-14",
            "quantity": 211,
            "urgency": "normal",
        },
    ).json()

    with Session(engine) as session:
        decision = session.execute(
            text("""SELECT inputs_json,required_tier FROM policy_decisions
              WHERE request_id=:request AND phase='final'
              ORDER BY evaluated_at DESC LIMIT 1"""),
            {"request": second["request_id"]},
        ).mappings().one()

    inputs = json.loads(decision["inputs_json"])
    assert first["state"] == "AWAITING_APPROVAL"
    assert second["state"] == "AWAITING_APPROVAL"
    assert inputs["aggregate_base_minor"] == 505_200
    assert decision["required_tier"] == 2
