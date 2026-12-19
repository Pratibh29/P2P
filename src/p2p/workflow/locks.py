from sqlalchemy import text
from sqlalchemy.orm import Session


def acquire_cost_center_lock(session: Session, cost_center_id: str) -> None:
    dialect = session.get_bind().dialect.name
    if dialect == "sqlite":
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")
    elif dialect == "postgresql":
        session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
            {"key": f"p2p-cost-center:{cost_center_id}"},
        )
    else:
        raise RuntimeError(f"unsupported database dialect for workflow locking: {dialect}")
