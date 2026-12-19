# P2P Procurement Agent

A demo purchase-to-pay application with a React testing console and a Python API.
It models purchase intake, policy checks, supplier and contract lookup, purchase
order drafting, human approval, mock ERP reservation, and per-request audit trails.

## Technology

- **Backend:** Python 3.12+, FastAPI, Pydantic v2, SQLAlchemy 2, SQLite
- **Frontend:** React, Vite, JavaScript
- **Policy configuration:** YAML
- **Tests and quality:** pytest, Hypothesis, Ruff

The workflow is deterministic: the backend executes explicit state transitions and
the React app is a control panel for trying the workflow. No live LLM is connected;
the LLM port, deterministic fake, optional Anthropic adapter, and numeric guard are
advisory-only and are not called by policy or approval logic. The ERP is a local
mock, not an external purchasing system.

## Run locally (Windows PowerShell)

Open two terminals from the project root.

### 1. Start the API

```powershell
.\.venv\Scripts\Activate.ps1
$env:PYTHONPATH = "src"
python -m uvicorn p2p.main:app --reload
```

The API is at `http://127.0.0.1:8000`; its Swagger UI is at
`http://127.0.0.1:8000/docs`.

### 2. Start the React console

```powershell
cd frontend
npm install
npm run dev
```

Open `http://127.0.0.1:5173`. The development console calls the API at
`http://127.0.0.1:8000`.

If the Python virtual environment is not present yet:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
```

## Try the demo

1. Submit a request from the form. The demo seeds requester `u_alice`, cost center
   `CC-100`, and a small sample catalog.
2. The workflow checks the SKU, requester/cost center, supplier status/documents,
   contracted price, and available mock budget.
3. If approval is required, review it in the approval queue. The seeded approver is
   `u_dir`.
4. Inspect the request trace and audit-chain verification result.
5. Try an unknown SKU to see an intake rejection. Try other quantities/SKUs to see
   different pricing and approval outcomes.
6. Change a quote while a request awaits approval to exercise repricing and
   approval binding to the new draft.
7. Use **Run sweep** to expire pending approvals and retry due ERP commits.

The current UI uses seeded demo identities and does not provide production
authentication. The approval request includes a demo approver ID for exercising
the workflow; do not treat it as a secure identity system.

## HTTP API

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/health` | API health check |
| `POST` | `/requests` | Submit a purchase request; requires `Idempotency-Key` |
| `GET` | `/requests` | List recent requests in the caller's role scope |
| `GET` | `/requests/{request_id}` | Get request and workflow status |
| `GET` | `/requests/{request_id}/audit` | Read audit events |
| `GET` | `/requests/{request_id}/audit/verify` | Verify the request hash chain |
| `GET` | `/approvals` | List approval records |
| `POST` | `/approvals/{approval_id}/decision` | Approve or reject an approval |
| `POST` | `/requests/{request_id}/cancel` | Cancel a request |
| `POST` | `/admin/sweep` | Expire overdue approvals and retry ERP commits |
| `POST` | `/admin/suppliers/{supplier_id}/remediation` | Recheck blocked supplier requests |

Use `/docs` for interactive request/response schemas.

## Project layout

```text
src/p2p/                 FastAPI backend and workflow
  audit/                 Append-only hash-chained audit log
  db/                    SQLite schema, session, and demo seed data
  domain/                Request models, workflow states, clock, integer money
  erp/                   Mock ERP PO creation and budget reservation
  policy/                YAML-backed policy parsing and decision functions
  workflow/               Request processing and approval handling
  llm/                   LLM port, fake, optional adapter, and numeric guard
policies/                 Procurement policy-as-data
frontend/                 React + Vite demo console
tests/                    Backend tests
evals/                    YAML-backed workflow scenarios
docs/                     Detailed explanation and implementation boundaries
```

## Checks

```powershell
$env:PYTHONPATH = "src"
python -m pytest -q
python -m ruff check src tests migrations
cd frontend
npm run build
```

See [docs/PROJECT_EXPLANATION.md](docs/PROJECT_EXPLANATION.md) for the architecture,
workflow, data model, UI guide, and current demo limitations.
