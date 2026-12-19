import hashlib
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import text

from p2p.db.session import engine
from p2p.main import app

_SCENARIO_FILE = Path(__file__).resolve().parents[1] / "evals" / "scenarios.yaml"
_SCENARIOS = yaml.safe_load(_SCENARIO_FILE.read_text(encoding="utf-8"))["scenarios"]


@pytest.mark.parametrize("scenario", _SCENARIOS, ids=lambda item: item["id"])
def test_scenario_oracles_and_global_invariants(scenario: dict[str, object]) -> None:
    quantity = int(scenario["quantity"])
    sku = str(scenario["sku"])
    today = datetime.now(UTC).date().isoformat()
    fingerprint = hashlib.sha256(
        f"u_alice|CC-100|{sku}|{quantity}|{today}".encode()
    ).hexdigest()
    with engine.connect() as connection:
        duplicate_of = connection.execute(
            text("""SELECT request_id FROM purchase_requests
              WHERE dedupe_fingerprint=:fingerprint ORDER BY created_at DESC LIMIT 1"""),
            {"fingerprint": fingerprint},
        ).scalar()

    with TestClient(app, headers={"X-Principal-ID": "u_alice"}) as client:
        response = client.post(
            "/requests",
            headers={"Idempotency-Key": f"eval-{scenario['id']}-{uuid4()}"},
            json={
                "cost_center": "CC-100",
                "sku": sku,
                "quantity": quantity,
                "urgency": "normal",
                "acknowledges_duplicate_of": duplicate_of,
            },
        )
        assert response.status_code == 200
        request_id = response.json()["request_id"]
        details = client.get(f"/requests/{request_id}").json()
        assert details["state"] == scenario["expected_state"]
        assert details["reason_code"] == scenario["expected_reason"]
        assert client.get(f"/requests/{request_id}/audit/verify").json()["valid"] is True

        if details["state"] == "AWAITING_APPROVAL":
            approvals = client.get("/approvals", headers={"X-Principal-ID": "u_dir"}).json()
            pending = [
                item for item in approvals
                if item["request_id"] == request_id and item["status"] == "pending"
            ]
            assert len(pending) == 1
            assert pending[0]["draft_hash"] == details["draft"]["draft_hash"]

        with engine.connect() as connection:
            po_count = connection.execute(
                text("SELECT COUNT(*) FROM erp_purchase_orders WHERE request_id=:r"),
                {"r": request_id},
            ).scalar_one()
            ledger_count = connection.execute(
                text("""SELECT COUNT(*) FROM erp_ledger_entries
                  WHERE po_number IN (SELECT po_number FROM erp_purchase_orders WHERE request_id=:r)"""),
                {"r": request_id},
            ).scalar_one()
        if details["state"] == "COMPLETED":
            assert po_count == ledger_count == 1
        else:
            assert po_count == ledger_count == 0
