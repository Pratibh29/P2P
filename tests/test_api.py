from hashlib import sha256
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text

from p2p.db.session import engine
from p2p.domain.clock import Clock
from p2p.main import app
from p2p.workflow import runner


def lap_request_payload() -> dict[str, object]:
    quantity = 100 + uuid4().int % 150
    fingerprint = sha256(
        f"u_alice|CC-100|LAP-14|{quantity}|{Clock().now().date().isoformat()}".encode()
    ).hexdigest()
    with engine.connect() as connection:
        duplicate_of = connection.execute(
            text("""SELECT request_id FROM purchase_requests
              WHERE dedupe_fingerprint=:fingerprint ORDER BY created_at DESC LIMIT 1"""),
            {"fingerprint": fingerprint},
        ).scalar()
    return {
        "cost_center": "CC-100",
        "sku": "LAP-14",
        "quantity": quantity,
        "urgency": "normal",
        "acknowledges_duplicate_of": duplicate_of,
    }


def test_request_and_approval_flow() -> None:
    with TestClient(app, headers={"X-Principal-ID": "u_alice"}) as client:
        response = client.post(
            "/requests",
            headers={"Idempotency-Key": f"test-api-{uuid4()}"},
            json=lap_request_payload(),
        )
        assert response.status_code == 200
        request = response.json()
        assert request["state"] in {"AWAITING_APPROVAL", "COMPLETED"}
        history = client.get("/requests")
        assert history.status_code == 200
        assert any(item["request_id"] == request["request_id"] for item in history.json())

        if request["state"] == "AWAITING_APPROVAL":
            approvals = client.get(
                "/approvals", headers={"X-Principal-ID": "u_dir"}
            ).json()
            approval = next(a for a in approvals if a["request_id"] == request["request_id"])
            result = client.post(
                f"/approvals/{approval['approval_id']}/decision",
                headers={"X-Principal-ID": "u_dir"},
                json={
                    "decision": "approve",
                    "draft_hash": approval["draft_hash"],
                },
            )
            assert result.status_code == 200

        request = client.get(f"/requests/{request['request_id']}").json()
        assert request["state"] in {"COMPLETED", "PRECOMMIT_CHECK"}
        verify = client.get(
            f"/requests/{request['request_id']}/audit/verify",
            headers={"X-Principal-ID": "u_alice"},
        ).json()
        assert verify["valid"] is True


def test_erp_timeout_after_commit_is_replayed_without_duplicate_po(monkeypatch) -> None:
    original_create_po = runner.create_po

    def timeout_after_commit(*args, **kwargs):
        return original_create_po(*args, **kwargs, simulate_timeout_after_commit=True)

    monkeypatch.setattr(runner, "create_po", timeout_after_commit)
    request_key = f"timeout-replay-{uuid4()}"
    with TestClient(app, headers={"X-Principal-ID": "u_alice"}) as client:
        response = client.post(
            "/requests",
            headers={"Idempotency-Key": request_key},
            json=lap_request_payload(),
        )
        assert response.status_code == 200
        request = response.json()
        assert request["state"] == "AWAITING_APPROVAL"

        approvals = client.get(
            "/approvals", headers={"X-Principal-ID": "u_dir"}
        ).json()
        approval = next(a for a in approvals if a["request_id"] == request["request_id"])
        decision = client.post(
            f"/approvals/{approval['approval_id']}/decision",
            headers={"X-Principal-ID": "u_dir"},
            json={"decision": "approve", "draft_hash": approval["draft_hash"]},
        )
        assert decision.status_code == 200
        assert client.get(f"/requests/{request['request_id']}").json()["state"] == "COMMITTING"

        with engine.begin() as connection:
            connection.execute(
                text("UPDATE workflow_runs SET wake_at='2000-01-01T00:00:00+00:00' WHERE request_id=:r"),
                {"r": request["request_id"]},
            )

        sweep = client.post("/admin/sweep", headers={"X-Principal-ID": "u_ops"})
        assert sweep.status_code == 200
        assert client.get(f"/requests/{request['request_id']}").json()["state"] == "COMPLETED"
        with engine.connect() as connection:
            po_count = connection.execute(
                text("SELECT COUNT(*) FROM erp_purchase_orders WHERE request_id=:r"),
                {"r": request["request_id"]},
            ).scalar_one()
        assert po_count == 1


def test_price_increase_requires_fresh_approval() -> None:
    with engine.begin() as connection:
        connection.execute(
            text("UPDATE price_tiers SET unit_price_micro=12000000 WHERE contract_price_id='CP-001'")
        )
    try:
        with TestClient(app, headers={"X-Principal-ID": "u_alice"}) as client:
            response = client.post(
                "/requests",
                headers={"Idempotency-Key": f"price-increase-{uuid4()}"},
                json=lap_request_payload(),
            )
            request = response.json()
            approvals = client.get("/approvals", headers={"X-Principal-ID": "u_dir"}).json()
            initial = next(a for a in approvals if a["request_id"] == request["request_id"])
            old_hash = initial["draft_hash"]
            with engine.begin() as connection:
                connection.execute(
                    text("UPDATE price_tiers SET unit_price_micro=13000000 WHERE contract_price_id='CP-001'")
                )
            result = client.post(
                f"/approvals/{initial['approval_id']}/decision",
                headers={"X-Principal-ID": "u_dir"},
                json={"decision": "approve", "draft_hash": old_hash},
            )
            assert result.status_code == 200
            assert client.get(f"/requests/{request['request_id']}").json()["state"] == "AWAITING_APPROVAL"

            approvals = client.get("/approvals", headers={"X-Principal-ID": "u_dir"}).json()
            pending = next(
                a for a in approvals
                if a["request_id"] == request["request_id"] and a["status"] == "pending"
            )
            assert pending["draft_hash"] != old_hash
            result = client.post(
                f"/approvals/{pending['approval_id']}/decision",
                headers={"X-Principal-ID": "u_dir"},
                json={"decision": "approve", "draft_hash": pending["draft_hash"]},
            )
            assert result.status_code == 200
            assert client.get(f"/requests/{request['request_id']}").json()["state"] == "COMPLETED"
    finally:
        with engine.begin() as connection:
            connection.execute(
                text("UPDATE price_tiers SET unit_price_micro=12000000 WHERE contract_price_id='CP-001'")
            )


def test_price_decrease_carries_forward_valid_approval() -> None:
    with engine.begin() as connection:
        connection.execute(
            text("UPDATE price_tiers SET unit_price_micro=12000000 WHERE contract_price_id='CP-001'")
        )
    try:
        with TestClient(app, headers={"X-Principal-ID": "u_alice"}) as client:
            response = client.post(
                "/requests",
                headers={"Idempotency-Key": f"price-decrease-{uuid4()}"},
                json=lap_request_payload(),
            )
            request = response.json()
            approvals = client.get("/approvals", headers={"X-Principal-ID": "u_dir"}).json()
            initial = next(a for a in approvals if a["request_id"] == request["request_id"])
            with engine.begin() as connection:
                connection.execute(
                    text("UPDATE price_tiers SET unit_price_micro=11000000 WHERE contract_price_id='CP-001'")
                )
            result = client.post(
                f"/approvals/{initial['approval_id']}/decision",
                headers={"X-Principal-ID": "u_dir"},
                json={"decision": "approve", "draft_hash": initial["draft_hash"]},
            )
            assert result.status_code == 200
            assert client.get(f"/requests/{request['request_id']}").json()["state"] == "COMPLETED"
            audit = client.get(
                f"/requests/{request['request_id']}/audit",
                headers={"X-Principal-ID": "u_alice"},
            )
            assert audit.status_code == 200
            assert any(item["event_type"] == "APPROVAL_CARRIED_FORWARD"
                       for item in audit.json())
    finally:
        with engine.begin() as connection:
            connection.execute(
                text("UPDATE price_tiers SET unit_price_micro=12000000 WHERE contract_price_id='CP-001'")
            )


def test_supplier_revocation_blocks_commit_after_approval() -> None:
    with TestClient(app, headers={"X-Principal-ID": "u_alice"}) as client:
        response = client.post(
            "/requests",
            headers={"Idempotency-Key": f"supplier-revoked-{uuid4()}"},
            json=lap_request_payload(),
        )
        request = response.json()
        approvals = client.get("/approvals", headers={"X-Principal-ID": "u_dir"}).json()
        approval = next(a for a in approvals if a["request_id"] == request["request_id"])
        with engine.begin() as connection:
            connection.execute(
                text("UPDATE suppliers SET sanctions_flag=1 WHERE supplier_id='SUP-001'")
            )
        try:
            result = client.post(
                f"/approvals/{approval['approval_id']}/decision",
                headers={"X-Principal-ID": "u_dir"},
                json={"decision": "approve", "draft_hash": approval["draft_hash"]},
            )
            assert result.status_code == 200
            details = client.get(f"/requests/{request['request_id']}").json()
            assert details["state"] == "REJECTED"
            assert details["reason_code"] == "SUPPLIER_BLOCKED"
            with engine.connect() as connection:
                po_count = connection.execute(
                    text("SELECT COUNT(*) FROM erp_purchase_orders WHERE request_id=:r"),
                    {"r": request["request_id"]},
                ).scalar_one()
            assert po_count == 0
        finally:
            with engine.begin() as connection:
                connection.execute(
                    text("UPDATE suppliers SET sanctions_flag=0 WHERE supplier_id='SUP-001'")
                )


def test_approval_rejects_stale_hash_and_separation_of_duties() -> None:
    with TestClient(app, headers={"X-Principal-ID": "u_alice"}) as client:
        response = client.post(
            "/requests",
            headers={"Idempotency-Key": f"approval-guards-{uuid4()}"},
            json=lap_request_payload(),
        )
        request = response.json()
        approvals = client.get("/approvals", headers={"X-Principal-ID": "u_dir"}).json()
        approval = next(a for a in approvals if a["request_id"] == request["request_id"])
        stale = client.post(
            f"/approvals/{approval['approval_id']}/decision",
            headers={"X-Principal-ID": "u_dir"},
            json={"decision": "approve", "draft_hash": "0" * 64},
        )
        assert stale.status_code == 422
        assert client.get(f"/requests/{request['request_id']}").json()["state"] == "AWAITING_APPROVAL"

        with engine.begin() as connection:
            connection.execute(
                text("UPDATE principals SET role='approver',approver_tier=3 WHERE user_id='u_alice'")
            )
        try:
            self_approval = client.post(
                f"/approvals/{approval['approval_id']}/decision",
                headers={"X-Principal-ID": "u_alice"},
                json={"decision": "approve", "draft_hash": approval["draft_hash"]},
            )
            assert self_approval.status_code == 403
            assert self_approval.json()["detail"] == "SEPARATION_OF_DUTIES"
        finally:
            with engine.begin() as connection:
                connection.execute(
                    text("UPDATE principals SET role='requester',approver_tier=0 WHERE user_id='u_alice'")
                )
