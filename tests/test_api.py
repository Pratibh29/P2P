from fastapi.testclient import TestClient

from p2p.main import app


def test_request_and_approval_flow() -> None:
    with TestClient(app) as client:
        response = client.post(
            "/requests",
            headers={"Idempotency-Key": "test-api-key"},
            json={
                "requester": "u_alice",
                "cost_center": "CC-100",
                "sku": "LAP-14",
                "quantity": 12,
                "urgency": "normal",
            },
        )
        assert response.status_code == 200
        request = response.json()
        assert request["state"] in {"AWAITING_APPROVAL", "COMPLETED"}

        if request["state"] == "AWAITING_APPROVAL":
            approvals = client.get("/approvals").json()
            approval = next(a for a in approvals if a["request_id"] == request["request_id"])
            result = client.post(
                f"/approvals/{approval['approval_id']}/decision",
                params={
                    "decision": "approve",
                    "approver_id": "u_dir",
                    "draft_hash": approval["draft_hash"],
                },
            )
            assert result.status_code == 200

        request = client.get(f"/requests/{request['request_id']}").json()
        assert request["state"] in {"COMPLETED", "PRECOMMIT_CHECK"}
        verify = client.get(f"/requests/{request['request_id']}/audit/verify").json()
        assert verify["valid"] is True
