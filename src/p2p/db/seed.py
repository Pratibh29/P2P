from sqlalchemy import text
from sqlalchemy.orm import Session


def seed(session: Session) -> None:
    rows = [
        ("principals", "INSERT OR IGNORE INTO principals VALUES (:a,:b,:c,:d,:e,:f)",
         {"a": "u_alice", "b": "requester", "c": 0, "d": "CC-100", "e": 1, "f": None}),
        ("principals", "INSERT OR IGNORE INTO principals VALUES (:a,:b,:c,:d,:e,:f)",
         {"a": "u_dir", "b": "approver", "c": 3, "d": "*", "e": 1, "f": None}),
        ("cost", "INSERT OR IGNORE INTO cost_centers VALUES ('CC-100','u_alice',1)", {}),
        ("catalog", "INSERT OR IGNORE INTO catalog_items VALUES ('LAP-14','14-inch Laptop','IT','EA',1)", {}),
        ("catalog", "INSERT OR IGNORE INTO catalog_items VALUES ('OFF-PAPER','Office Paper','OFFICE','BOX',1)", {}),
        ("supplier", "INSERT OR IGNORE INTO suppliers VALUES ('SUP-001','Northstar Supplies','active',0,0,NULL,'US',1,'USD')", {}),
        ("supplier", "INSERT OR IGNORE INTO suppliers VALUES ('SUP-002','Fallback Office Co','active',0,0,NULL,'US',2,'EUR')", {}),
        ("doc", "INSERT OR IGNORE INTO supplier_documents VALUES ('DOC-001','SUP-001','W9','verified','2025-01-01','2030-12-31')", {}),
        ("doc", "INSERT OR IGNORE INTO supplier_documents VALUES ('DOC-002','SUP-002','W9','verified','2025-01-01','2030-12-31')", {}),
        ("screen", "INSERT OR IGNORE INTO sanctions_screenings VALUES ('SUP-001','2026-12-19T00:00:00Z','2026-12','clear')", {}),
        ("screen", "INSERT OR IGNORE INTO sanctions_screenings VALUES ('SUP-002','2026-12-19T00:00:00Z','2026-12','clear')", {}),
        ("contract", "INSERT OR IGNORE INTO contract_prices VALUES ('CP-001','CON-001','SUP-001','LAP-14','USD','2025-01-01','2030-12-31')", {}),
        ("tier", "INSERT OR IGNORE INTO price_tiers VALUES ('CP-001',1,NULL,12000000)", {}),
        ("contract", "INSERT OR IGNORE INTO contract_prices VALUES ('CP-002','CON-002','SUP-002','OFF-PAPER','USD','2025-01-01','2030-12-31')", {}),
        ("fx", "INSERT OR IGNORE INTO fx_rates VALUES ('USD','USD','1','2026-12-19T00:00:00Z','seed')", {}),
        ("fx", "INSERT OR IGNORE INTO fx_rates VALUES ('EUR','USD','1.1','2026-12-19T00:00:00Z','seed')", {}),
        ("budget", "INSERT OR IGNORE INTO erp_budgets VALUES ('CC-100','2026-12',100000000,0,0)", {}),
    ]
    for _, statement, params in rows:
        session.execute(text(statement), params)
    session.commit()
