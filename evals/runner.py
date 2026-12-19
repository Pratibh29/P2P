from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session


@dataclass
class MutableClock:
    value: datetime

    def now(self) -> datetime:
        return self.value

    def advance(self, *, days: int = 0, hours: int = 0) -> None:
        self.value += timedelta(days=days, hours=hours)


_MUTATIONS: dict[str, tuple[str, str, frozenset[str]]] = {
    "supplier": ("suppliers", "supplier_id", frozenset({
        "status", "sanctions_flag", "hold_flag", "hold_reason",
    })),
    "document": ("supplier_documents", "doc_id", frozenset({
        "status", "valid_from", "valid_to",
    })),
    "price": ("price_tiers", "contract_price_id", frozenset({
        "unit_price_micro", "max_qty",
    })),
    "budget": ("erp_budgets", "cost_center_id", frozenset({
        "allocated_minor",
    })),
    "principal": ("principals", "user_id", frozenset({
        "role", "approver_tier",
    })),
    "screening": ("sanctions_screenings", "supplier_id", frozenset({
        "result", "screened_at", "list_version",
    })),
}


def _mutate(session: Session, mutation: dict[str, Any], clock: MutableClock) -> None:
    try:
        table, key_column, allowed_columns = _MUTATIONS[mutation["entity"]]
    except KeyError as exc:
        raise ValueError(f"unsupported scenario mutation: {mutation}") from exc
    key = mutation.get("key")
    values = mutation.get("values")
    if not isinstance(key, dict) or set(key) != {key_column}:
        raise ValueError(f"mutation key must contain only {key_column}")
    if not isinstance(values, dict) or not values or not set(values).issubset(allowed_columns):
        raise ValueError(f"mutation values must use allowed columns: {sorted(allowed_columns)}")
    if mutation["entity"] == "budget":
        where = "cost_center_id=:key AND fiscal_period=:period"
        parameters = {f"value_{column}": value for column, value in values.items()}
        parameters.update({"key": key[key_column], "period": clock.now().strftime("%Y-%m")})
    else:
        where = f"{key_column}=:key"
        parameters = {f"value_{column}": value for column, value in values.items()}
        parameters["key"] = key[key_column]
    assignments = ", ".join(
        f"{column}=:value_{column}" for column in values
    )
    updated = session.execute(
        text(f"UPDATE {table} SET {assignments} WHERE {where}"),
        parameters,
    )
    if updated.rowcount == 0:
        raise LookupError(f"scenario fixture row not found: {mutation}")
    session.commit()


def run_scenario(
    scenario: dict[str, Any],
    client: TestClient,
    session: Session,
    clock: MutableClock,
) -> dict[str, dict[str, Any]]:
    requests: dict[str, dict[str, Any]] = {}
    observations: dict[str, dict[str, Any]] = {}
    for action in scenario["actions"]:
        if "submit" in action:
            config = action["submit"]
            response = client.post(
                "/requests",
                headers={
                    "Idempotency-Key": config.get(
                        "key", f"eval-{scenario['id']}-{config['as']}"
                    ),
                    "X-Principal-ID": config.get("requester", "u_alice"),
                },
                json=config["payload"],
            )
            expected_status = config.get("expected_status", 200)
            if response.status_code != expected_status:
                raise AssertionError(
                    f"{scenario['id']} submit expected {expected_status}, got "
                    f"{response.status_code}: {response.text}"
                )
            alias = config["as"]
            observations[alias] = {"status_code": response.status_code}
            if response.status_code == 200:
                body = response.json()
                requests[alias] = body
                observations[alias].update(body)
        elif "resubmit" in action:
            alias = action["resubmit"]
            if alias not in requests:
                raise ValueError(f"unknown request alias: {alias}")
            original = requests[alias]
            config = next(step["submit"] for step in scenario["actions"]
                          if "submit" in step and step["submit"]["as"] == alias)
            response = client.post(
                "/requests",
                headers={
                    "Idempotency-Key": config.get(
                        "key", f"eval-{scenario['id']}-{alias}"
                    ),
                    "X-Principal-ID": config.get("requester", "u_alice"),
                },
                json=config["payload"],
            )
            if response.status_code != 200:
                raise AssertionError(f"{scenario['id']} idempotent replay failed")
            replay = response.json()
            if replay["request_id"] != original["request_id"] or not replay["replayed"]:
                raise AssertionError(f"{scenario['id']} returned a non-idempotent replay")
            observations[alias]["replay"] = replay
        elif "mutate" in action:
            _mutate(session, action["mutate"], clock)
        elif "advance" in action:
            clock.advance(**action["advance"])
        elif "approve" in action:
            config = action["approve"]
            request = requests[config["request"]]
            approval_list = client.get(
                "/approvals", headers={"X-Principal-ID": config.get("actor", "u_dir")}
            )
            if approval_list.status_code != 200:
                observations[f"{config['request']}_approval"] = {
                    "status_code": approval_list.status_code
                }
                continue
            approval = next(
                item for item in approval_list.json()
                if item["request_id"] == request["request_id"] and item["status"] == "pending"
            )
            decision_body = {
                "decision": config.get("decision", "approve"),
                "draft_hash": config.get("draft_hash", approval["draft_hash"]),
                "reason": config.get("reason"),
            }
            response = client.post(
                f"/approvals/{approval['approval_id']}/decision",
                headers={"X-Principal-ID": config.get("actor", "u_dir")},
                json=decision_body,
            )
            observations[f"{config['request']}_approval"] = {
                "status_code": response.status_code,
                "body": response.json(),
            }
            expected_status = config.get("expected_status", 200)
            if response.status_code != expected_status:
                raise AssertionError(
                    f"{scenario['id']} approval expected {expected_status}, got "
                    f"{response.status_code}: {response.text}"
                )
        elif "sweep" in action:
            config = action["sweep"] or {}
            response = client.post(
                "/admin/sweep",
                headers={"X-Principal-ID": config.get("actor", "u_ops")},
            )
            if response.status_code != config.get("expected_status", 200):
                raise AssertionError(f"{scenario['id']} sweep failed: {response.text}")
        else:
            raise ValueError(f"unsupported scenario action: {action}")

    for alias, request in requests.items():
        response = client.get(f"/requests/{request['request_id']}")
        if response.status_code != 200:
            raise AssertionError(f"{scenario['id']} could not read request {alias}")
        observations[alias]["details"] = response.json()
    return observations
