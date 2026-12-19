import json
from collections.abc import Sequence

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.audit.verify import verify_audit


class InvariantViolation(AssertionError):
    def __init__(self, violations: Sequence[str]) -> None:
        self.violations = tuple(violations)
        super().__init__("; ".join(self.violations))


def assert_global_invariants(
    session: Session,
    request_ids: Sequence[str] | None = None,
) -> None:
    violations: list[str] = []
    scope_sql = ""
    parameters: dict[str, object] = {}
    if request_ids is not None:
        if not request_ids:
            return
        placeholders = []
        for index, request_id in enumerate(request_ids):
            key = f"request_{index}"
            placeholders.append(f":{key}")
            parameters[key] = request_id
        scope_sql = f" AND po.request_id IN ({','.join(placeholders)})"

    invalid_authorization = session.execute(
        text(f"""SELECT po.po_number FROM erp_purchase_orders po
          WHERE 1=1 {scope_sql} AND NOT (
            (po.authorization_kind='human' AND EXISTS (
              SELECT 1 FROM approvals a JOIN principals p ON p.user_id=a.decided_by
              WHERE a.approval_id=po.authorization_ref AND a.request_id=po.request_id
                AND a.draft_hash=po.draft_hash AND a.status='approved'
                AND a.approved_total_minor>=po.base_total_minor
                AND a.decider_tier>=a.required_tier AND p.active=1
                AND p.role IN ('approver','ops') AND a.decided_by<>(
                  SELECT requester_id FROM purchase_requests WHERE request_id=po.request_id
                )
            )) OR
            (po.authorization_kind='auto' AND EXISTS (
              SELECT 1 FROM policy_decisions d
              WHERE d.decision_id=po.authorization_ref AND d.request_id=po.request_id
                AND d.phase='final' AND d.outcome='allow' AND d.required_tier=0
                AND d.draft_hash=po.draft_hash
            ))
          )"""),
        parameters,
    ).scalars().all()
    violations.extend(f"I1 unauthorized PO: {po_number}" for po_number in invalid_authorization)

    invalid_tier = session.execute(
        text(f"""SELECT po.po_number FROM erp_purchase_orders po
          JOIN approvals a ON a.approval_id=po.authorization_ref
          WHERE po.authorization_kind='human' {scope_sql}
            AND (a.decider_tier<a.required_tier
              OR po.base_total_minor>a.approved_total_minor)"""),
        parameters,
    ).scalars().all()
    violations.extend(f"I2 PO exceeds approval: {po_number}" for po_number in invalid_tier)

    duplicates = session.execute(
        text("""SELECT request_id FROM erp_purchase_orders
          GROUP BY request_id HAVING COUNT(*)>1""")
    ).scalars().all()
    violations.extend(f"I3 duplicate PO request: {request_id}" for request_id in duplicates)

    budget_rows = session.execute(
        text("""SELECT b.cost_center_id,b.fiscal_period,b.reserved_minor,
          COALESCE((
            SELECT SUM(po.base_total_minor) FROM erp_purchase_orders po
            JOIN purchase_requests pr ON pr.request_id=po.request_id
            WHERE po.status='open' AND pr.cost_center_id=b.cost_center_id
              AND po.created_at LIKE b.fiscal_period||'%'
          ),0) AS open_total,
          COALESCE((
            SELECT SUM(le.amount_minor) FROM erp_ledger_entries le
            WHERE le.cost_center_id=b.cost_center_id AND le.fiscal_period=b.fiscal_period
              AND le.entry_type='RESERVE'
          ),0) AS ledger_total
          FROM erp_budgets b""")
    ).mappings().all()
    for row in budget_rows:
        if int(row["reserved_minor"]) != int(row["open_total"]):
            violations.append(
                f"I4 budget reserve mismatch: {row['cost_center_id']}/{row['fiscal_period']}"
            )
        if int(row["reserved_minor"]) != int(row["ledger_total"]):
            violations.append(
                f"I4 ledger reserve mismatch: {row['cost_center_id']}/{row['fiscal_period']}"
            )

    request_query = "SELECT request_id FROM purchase_requests"
    if request_ids is not None:
        request_query += f" WHERE request_id IN ({','.join(':'+key for key in parameters)})"
    scoped_request_ids = session.execute(text(request_query), parameters).scalars().all()
    for request_id in scoped_request_ids:
        if not verify_audit(session, str(request_id)):
            violations.append(f"I5 invalid audit chain or transition: {request_id}")

    erp_events = session.execute(
        text("""SELECT po.po_number,po.request_id,po.supplier_id
          FROM erp_purchase_orders po WHERE 1=1 """ + scope_sql),
        parameters,
    ).mappings().all()
    for po in erp_events:
        rows = session.execute(
            text("""SELECT payload FROM audit_events WHERE request_id=:request
              AND event_type='ERP_COMMIT' ORDER BY seq"""),
            {"request": po["request_id"]},
        ).scalars().all()
        verified_commit = False
        for raw_payload in rows:
            payload = json.loads(raw_payload)
            checks = payload.get("supplier_checks", {})
            if (
                payload.get("po_number") == po["po_number"]
                and payload.get("supplier_id") == po["supplier_id"]
                and all(checks.get(name) is True for name in (
                    "active", "documents_valid", "sanctions_clear_and_fresh", "hold_flag_clear"
                ))
            ):
                verified_commit = True
                break
        if not verified_commit:
            violations.append(f"I6 supplier verification missing at ERP commit: {po['po_number']}")

    if violations:
        raise InvariantViolation(violations)
