from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

SCHEMA_SQL = [
    """CREATE TABLE IF NOT EXISTS purchase_requests (
      request_id TEXT PRIMARY KEY, submission_key TEXT NOT NULL UNIQUE,
      dedupe_fingerprint TEXT NOT NULL, requester_id TEXT NOT NULL,
      cost_center_id TEXT NOT NULL, sku TEXT NOT NULL, quantity INTEGER NOT NULL,
      urgency TEXT NOT NULL, need_by_date TEXT, justification TEXT,
      acknowledges_duplicate_of TEXT, raw_payload TEXT NOT NULL, created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS workflow_runs (
      request_id TEXT PRIMARY KEY REFERENCES purchase_requests(request_id),
      state TEXT NOT NULL, reason_code TEXT, version INTEGER NOT NULL DEFAULT 0,
      policy_version TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0,
      attempt INTEGER NOT NULL DEFAULT 0, lease_owner TEXT, lease_until TEXT,
      wake_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS audit_events (
      seq INTEGER PRIMARY KEY AUTOINCREMENT, request_id TEXT NOT NULL,
      event_type TEXT NOT NULL, from_state TEXT, to_state TEXT,
      actor_type TEXT NOT NULL, actor_id TEXT NOT NULL, payload TEXT NOT NULL,
      prev_hash TEXT NOT NULL, entry_hash TEXT NOT NULL, created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS principals (
      user_id TEXT PRIMARY KEY, role TEXT NOT NULL, approver_tier INTEGER NOT NULL DEFAULT 0,
      cost_center_scope TEXT NOT NULL DEFAULT '*', active INTEGER NOT NULL DEFAULT 1,
      delegate_id TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS cost_centers (
      cost_center_id TEXT PRIMARY KEY, owner_id TEXT, active INTEGER NOT NULL DEFAULT 1
    )""",
    """CREATE TABLE IF NOT EXISTS catalog_items (
      sku TEXT PRIMARY KEY, description TEXT NOT NULL, category TEXT NOT NULL,
      uom TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1
    )""",
    """CREATE TABLE IF NOT EXISTS suppliers (
      supplier_id TEXT PRIMARY KEY, legal_name TEXT NOT NULL,
      status TEXT NOT NULL, sanctions_flag INTEGER NOT NULL DEFAULT 0,
      hold_flag INTEGER NOT NULL DEFAULT 0, hold_reason TEXT,
      jurisdiction TEXT NOT NULL, preferred_rank INTEGER NOT NULL,
      default_currency TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS supplier_documents (
      doc_id TEXT PRIMARY KEY, supplier_id TEXT NOT NULL, doc_type TEXT NOT NULL,
      status TEXT NOT NULL, valid_from TEXT, valid_to TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS sanctions_screenings (
      supplier_id TEXT NOT NULL, screened_at TEXT NOT NULL,
      list_version TEXT NOT NULL, result TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS contract_prices (
      contract_price_id TEXT PRIMARY KEY, contract_id TEXT NOT NULL,
      supplier_id TEXT NOT NULL, sku TEXT NOT NULL, currency TEXT NOT NULL,
      valid_from TEXT NOT NULL, valid_to TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS price_tiers (
      contract_price_id TEXT NOT NULL, min_qty INTEGER NOT NULL,
      max_qty INTEGER, unit_price_micro INTEGER NOT NULL,
      PRIMARY KEY(contract_price_id, min_qty)
    )""",
    """CREATE TABLE IF NOT EXISTS fx_rates (
      from_ccy TEXT NOT NULL, to_ccy TEXT NOT NULL, rate_text TEXT NOT NULL,
      as_of TEXT NOT NULL, source TEXT NOT NULL, PRIMARY KEY(from_ccy, to_ccy, as_of)
    )""",
    """CREATE TABLE IF NOT EXISTS policy_decisions (
      decision_id TEXT PRIMARY KEY, request_id TEXT NOT NULL, phase TEXT NOT NULL,
      policy_version TEXT NOT NULL, policy_hash TEXT NOT NULL, inputs_json TEXT NOT NULL,
      draft_hash TEXT,
      outcome TEXT NOT NULL, required_tier INTEGER NOT NULL DEFAULT 0,
      violations_json TEXT NOT NULL, citations_json TEXT NOT NULL, evaluated_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS supplier_selections (
      request_id TEXT PRIMARY KEY, supplier_id TEXT NOT NULL,
      preferred INTEGER NOT NULL, evidence_json TEXT NOT NULL, selected_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS price_quotes (
      quote_id TEXT PRIMARY KEY, request_id TEXT NOT NULL, supplier_id TEXT NOT NULL,
      sku TEXT NOT NULL, quantity INTEGER NOT NULL, currency TEXT NOT NULL,
      unit_price_micro INTEGER NOT NULL, tier_min_qty INTEGER NOT NULL,
      contract_id TEXT NOT NULL, contract_price_id TEXT NOT NULL,
      fx_rate_to_base TEXT NOT NULL, price_source_hash TEXT NOT NULL,
      issued_at TEXT NOT NULL, expires_at TEXT NOT NULL, status TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS po_drafts (
      draft_id TEXT PRIMARY KEY, request_id TEXT NOT NULL, revision INTEGER NOT NULL,
      supplier_id TEXT NOT NULL, currency TEXT NOT NULL, subtotal_minor INTEGER NOT NULL,
      tax_minor INTEGER NOT NULL, total_minor INTEGER NOT NULL, base_total_minor INTEGER NOT NULL,
      draft_hash TEXT NOT NULL, citations_json TEXT NOT NULL, narrative TEXT,
      status TEXT NOT NULL, supersedes_draft_id TEXT, UNIQUE(request_id, revision)
    )""",
    """CREATE TABLE IF NOT EXISTS po_draft_lines (
      draft_id TEXT NOT NULL, line_no INTEGER NOT NULL, sku TEXT NOT NULL,
      description TEXT NOT NULL, quantity INTEGER NOT NULL, uom TEXT NOT NULL,
      unit_price_micro INTEGER NOT NULL, line_total_minor INTEGER NOT NULL,
      quote_id TEXT, PRIMARY KEY(draft_id, line_no)
    )""",
    """CREATE TABLE IF NOT EXISTS approvals (
      approval_id TEXT PRIMARY KEY, request_id TEXT NOT NULL, draft_id TEXT NOT NULL,
      draft_hash TEXT NOT NULL, approved_total_minor INTEGER NOT NULL,
      required_tier INTEGER NOT NULL, status TEXT NOT NULL,
      requested_at TEXT NOT NULL, expires_at TEXT NOT NULL,
      decided_by TEXT, decider_tier INTEGER, decision_reason TEXT, decided_at TEXT
    )""",
    """CREATE UNIQUE INDEX IF NOT EXISTS ux_one_pending
      ON approvals(request_id) WHERE status='pending'""",
    """CREATE TABLE IF NOT EXISTS erp_idempotency (
      idem_key TEXT PRIMARY KEY, payload_hash TEXT NOT NULL,
      response_json TEXT NOT NULL, created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS erp_sequences (
      sequence_name TEXT PRIMARY KEY, next_value INTEGER NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS erp_purchase_orders (
      po_number TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE,
      idem_key TEXT NOT NULL UNIQUE, draft_hash TEXT NOT NULL,
      supplier_id TEXT NOT NULL, currency TEXT NOT NULL,
      total_minor INTEGER NOT NULL, base_total_minor INTEGER NOT NULL,
      authorization_kind TEXT NOT NULL, authorization_ref TEXT NOT NULL,
      status TEXT NOT NULL, created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS erp_po_lines (
      po_number TEXT NOT NULL, line_no INTEGER NOT NULL, sku TEXT NOT NULL,
      quantity INTEGER NOT NULL, unit_price_micro INTEGER NOT NULL,
      line_total_minor INTEGER NOT NULL, PRIMARY KEY(po_number, line_no)
    )""",
    """CREATE TABLE IF NOT EXISTS erp_budgets (
      cost_center_id TEXT NOT NULL, fiscal_period TEXT NOT NULL,
      allocated_minor INTEGER NOT NULL, reserved_minor INTEGER NOT NULL DEFAULT 0,
      consumed_minor INTEGER NOT NULL DEFAULT 0,
      PRIMARY KEY(cost_center_id, fiscal_period),
      CHECK(reserved_minor + consumed_minor <= allocated_minor)
    )""",
    """CREATE TABLE IF NOT EXISTS budget_commitments (
      request_id TEXT PRIMARY KEY, cost_center_id TEXT NOT NULL,
      fiscal_period TEXT NOT NULL, amount_minor INTEGER NOT NULL,
      status TEXT NOT NULL, created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS erp_ledger_entries (
      entry_id TEXT PRIMARY KEY, po_number TEXT NOT NULL,
      cost_center_id TEXT NOT NULL, fiscal_period TEXT NOT NULL,
      entry_type TEXT NOT NULL, amount_minor INTEGER NOT NULL, created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS tool_invocations (
      id INTEGER PRIMARY KEY AUTOINCREMENT, request_id TEXT NOT NULL,
      tool_name TEXT NOT NULL, tool_version TEXT NOT NULL, input_json TEXT NOT NULL,
      input_hash TEXT NOT NULL, output_json TEXT, ok INTEGER NOT NULL,
      error_code TEXT, audit_seq INTEGER NOT NULL, created_at TEXT NOT NULL
    )""",
]


def _create_triggers(conn: Connection) -> None:
    if conn.dialect.name == "sqlite":
        for table in ("audit_events", "erp_ledger_entries"):
            conn.execute(text(
                f"""CREATE TRIGGER IF NOT EXISTS {table}_no_update BEFORE UPDATE ON {table}
                BEGIN SELECT RAISE(ABORT, 'append-only'); END"""
            ))
            conn.execute(text(
                f"""CREATE TRIGGER IF NOT EXISTS {table}_no_delete BEFORE DELETE ON {table}
                BEGIN SELECT RAISE(ABORT, 'append-only'); END"""
            ))
        return

    conn.execute(text("""CREATE OR REPLACE FUNCTION reject_immutable_mutation()
      RETURNS trigger LANGUAGE plpgsql AS $$
      BEGIN RAISE EXCEPTION 'append-only'; END; $$"""))
    for table in ("audit_events", "erp_ledger_entries"):
        conn.execute(text(f"DROP TRIGGER IF EXISTS {table}_immutable ON {table}"))
        conn.execute(text(
            f"""CREATE TRIGGER {table}_immutable BEFORE UPDATE OR DELETE ON {table}
            FOR EACH ROW EXECUTE FUNCTION reject_immutable_mutation()"""
        ))


def _create_schema(conn: Connection) -> None:
    if conn.dialect.name == "sqlite":
        conn.execute(text("PRAGMA foreign_keys=ON"))
    for statement in SCHEMA_SQL:
        if conn.dialect.name != "sqlite":
            statement = statement.replace(
                "seq INTEGER PRIMARY KEY AUTOINCREMENT",
                "seq BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY",
            ).replace(
                "id INTEGER PRIMARY KEY AUTOINCREMENT",
                "id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY",
            )
        conn.execute(text(statement))
    conn.execute(text("""CREATE INDEX IF NOT EXISTS ix_pr_fp_created
      ON purchase_requests(dedupe_fingerprint,created_at)"""))
    conn.execute(text("""CREATE UNIQUE INDEX IF NOT EXISTS ux_one_pending
      ON approvals(request_id) WHERE status='pending'"""))
    _create_triggers(conn)


def init_db(bind: Engine | Connection) -> None:
    if isinstance(bind, Engine):
        with bind.begin() as conn:
            _create_schema(conn)
    else:
        _create_schema(bind)
