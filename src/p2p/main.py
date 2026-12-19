from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session

from p2p.api.admin import router as admin_router
from p2p.api.approvals import router as approvals_router
from p2p.api.audit import router as audit_router
from p2p.api.requests import router as requests_router
from p2p.config import get_settings
from p2p.db.seed import seed
from p2p.db.session import engine, migrate_to_head

app = FastAPI(title=get_settings().app_name)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

migrate_to_head()
with Session(engine) as startup_session:
    seed(startup_session)

app.include_router(requests_router)
app.include_router(approvals_router)
app.include_router(audit_router)
app.include_router(admin_router)


@app.get("/health", tags=["health"])
def health() -> dict[str, str]:
    return {"status": "ok"}
