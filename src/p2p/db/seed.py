from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.domain.clock import Clock


def seed(session: Session, clock: Clock | None = None) -> None:
    active_clock = clock or Clock()
    now = active_clock.now()
    fiscal_period = now.strftime("%Y-%m")
    screened_at = now.isoformat()
    rows: list[tuple[str, str, dict[str, Any]]] = [
        ("principals", "INSERT INTO principals VALUES (:a,:b,:c,:d,:e,:f) ON CONFLICT DO NOTHING",
         {"a": "u_alice", "b": "requester", "c": 0, "d": "CC-100", "e": 1, "f": None}),
        ("principals", "INSERT INTO principals VALUES (:a,:b,:c,:d,:e,:f) ON CONFLICT DO NOTHING",
         {"a": "u_dir", "b": "approver", "c": 3, "d": "*", "e": 1, "f": None}),
        ("principals", "INSERT INTO principals VALUES (:a,:b,:c,:d,:e,:f) ON CONFLICT DO NOTHING",
         {"a": "u_ops", "b": "ops", "c": 3, "d": "*", "e": 1, "f": None}),
        ("cost", "INSERT INTO cost_centers VALUES ('CC-100','u_alice',1) ON CONFLICT DO NOTHING", {}),
        ("catalog", "INSERT INTO catalog_items VALUES ('LAP-14','14-inch Laptop','IT','EA',1) ON CONFLICT DO NOTHING", {}),
        ("catalog", "INSERT INTO catalog_items VALUES ('OFF-PAPER','Office Paper','OFFICE','BOX',1) ON CONFLICT DO NOTHING", {}),
        ("supplier", "INSERT INTO suppliers VALUES ('SUP-001','Northstar Supplies','active',0,0,NULL,'US',1,'USD') ON CONFLICT DO NOTHING", {}),
        ("supplier", "INSERT INTO suppliers VALUES ('SUP-002','Fallback Office Co','active',0,0,NULL,'US',2,'EUR') ON CONFLICT DO NOTHING", {}),
        ("doc", "INSERT INTO supplier_documents VALUES ('DOC-001-TAX','SUP-001','TAX_ID','verified','2025-01-01','2030-12-31') ON CONFLICT DO NOTHING", {}),
        ("doc", "INSERT INTO supplier_documents VALUES ('DOC-001','SUP-001','W9','verified','2025-01-01','2030-12-31') ON CONFLICT DO NOTHING", {}),
        ("doc", "INSERT INTO supplier_documents VALUES ('DOC-002-TAX','SUP-002','TAX_ID','verified','2025-01-01','2030-12-31') ON CONFLICT DO NOTHING", {}),
        ("doc", "INSERT INTO supplier_documents VALUES ('DOC-002','SUP-002','W9','verified','2025-01-01','2030-12-31') ON CONFLICT DO NOTHING", {}),
        ("screen", "INSERT INTO sanctions_screenings VALUES ('SUP-001',:screened_at,'2026-12','clear')", {"screened_at": screened_at}),
        ("screen", "INSERT INTO sanctions_screenings VALUES ('SUP-002',:screened_at,'2026-12','clear')", {"screened_at": screened_at}),
        ("contract", "INSERT INTO contract_prices VALUES ('CP-001','CON-001','SUP-001','LAP-14','USD','2025-01-01','2030-12-31') ON CONFLICT DO NOTHING", {}),
        ("tier", "INSERT INTO price_tiers VALUES ('CP-001',1,NULL,12000000) ON CONFLICT DO NOTHING", {}),
        ("contract", "INSERT INTO contract_prices VALUES ('CP-002','CON-002','SUP-002','OFF-PAPER','USD','2025-01-01','2030-12-31') ON CONFLICT DO NOTHING", {}),
        ("tier", "INSERT INTO price_tiers VALUES ('CP-002',1,NULL,500000) ON CONFLICT DO NOTHING", {}),
        ("fx", "INSERT INTO fx_rates VALUES ('USD','USD','1',:as_of,'seed') ON CONFLICT DO NOTHING", {"as_of": screened_at}),
        ("fx", "INSERT INTO fx_rates VALUES ('EUR','USD','1.1',:as_of,'seed') ON CONFLICT DO NOTHING", {"as_of": screened_at}),
        ("budget", "INSERT INTO erp_budgets VALUES ('CC-100',:period,100000000,0,0) ON CONFLICT DO NOTHING", {"period": fiscal_period}),
    ]
    for _, statement, params in rows:
        session.execute(text(statement), params)
    session.commit()
