"""Add mock ERP PO number sequence.

Revision ID: 0003_erp_sequence
Revises: 0002_commitments
"""
from collections.abc import Sequence

from alembic import op
from sqlalchemy import text

revision: str = "0003_erp_sequence"
down_revision: str | None = "0002_commitments"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.get_bind().execute(text("""CREATE TABLE IF NOT EXISTS erp_sequences (
      sequence_name TEXT PRIMARY KEY, next_value INTEGER NOT NULL
    )"""))


def downgrade() -> None:
    op.drop_table("erp_sequences", if_exists=True)
