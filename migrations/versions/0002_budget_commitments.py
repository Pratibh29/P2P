"""Add reserved workflow budget commitments.

Revision ID: 0002_commitments
Revises: 0001_initial
"""
from collections.abc import Sequence

from alembic import op
from sqlalchemy import text

revision: str = "0002_commitments"
down_revision: str | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.get_bind().execute(text("""CREATE TABLE IF NOT EXISTS budget_commitments (
      request_id TEXT PRIMARY KEY, cost_center_id TEXT NOT NULL,
      fiscal_period TEXT NOT NULL, amount_minor INTEGER NOT NULL,
      status TEXT NOT NULL, created_at TEXT NOT NULL
    )"""))


def downgrade() -> None:
    op.drop_table("budget_commitments", if_exists=True)
