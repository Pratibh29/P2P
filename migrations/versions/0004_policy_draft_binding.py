"""Bind policy authorization to the exact draft hash.

Revision ID: 0004_policy_draft
Revises: 0003_erp_sequence
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy import text

revision: str = "0004_policy_draft"
down_revision: str | None = "0003_erp_sequence"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        columns = {row[1] for row in bind.exec_driver_sql("PRAGMA table_info(policy_decisions)")}
    else:
        columns = {
            row[0] for row in bind.execute(text("""SELECT column_name
              FROM information_schema.columns WHERE table_name='policy_decisions'"""))
        }
    if "draft_hash" not in columns:
            op.add_column("policy_decisions", sa.Column("draft_hash", sa.Text()))


def downgrade() -> None:
    op.drop_column("policy_decisions", "draft_hash")
