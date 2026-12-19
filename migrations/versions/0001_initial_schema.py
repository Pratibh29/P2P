"""Create the procurement schema.

Revision ID: 0001_initial
Revises:
"""
from collections.abc import Sequence

from alembic import op

from p2p.db.schema import init_db

revision: str = "0001_initial"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    init_db(op.get_bind())


def downgrade() -> None:
    tables = (
        "tool_invocations",
        "erp_ledger_entries",
        "erp_budgets",
        "budget_commitments",
        "erp_po_lines",
        "erp_purchase_orders",
        "erp_idempotency",
        "erp_sequences",
        "approvals",
        "po_draft_lines",
        "po_drafts",
        "price_quotes",
        "supplier_selections",
        "policy_decisions",
        "fx_rates",
        "price_tiers",
        "contract_prices",
        "sanctions_screenings",
        "supplier_documents",
        "suppliers",
        "catalog_items",
        "cost_centers",
        "principals",
        "audit_events",
        "workflow_runs",
        "purchase_requests",
    )
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        bind.exec_driver_sql("DROP TRIGGER IF EXISTS audit_events_no_update")
        bind.exec_driver_sql("DROP TRIGGER IF EXISTS audit_events_no_delete")
        bind.exec_driver_sql("DROP TRIGGER IF EXISTS erp_ledger_entries_no_update")
        bind.exec_driver_sql("DROP TRIGGER IF EXISTS erp_ledger_entries_no_delete")
    else:
        bind.exec_driver_sql("DROP FUNCTION IF EXISTS reject_immutable_mutation() CASCADE")
    for table in tables:
        op.drop_table(table, if_exists=True)
