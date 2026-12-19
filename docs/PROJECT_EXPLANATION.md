# P2P Procurement Agent — Project Explanation

## What this project is

This repository contains a small, runnable demonstration of a **purchase-to-pay
(P2P) procurement workflow**. A requester submits an item and quantity. The
backend validates the request against catalog and procurement data, calculates
contract pricing, prepares a draft purchase order, requests approval where the
policy calls for it, and can record the resulting order and budget reservation in
a local mock ERP.

The frontend is a React dashboard to exercise those backend flows without having
to construct API calls manually. The system is intended for local demonstration
and development, not as a production procurement or identity platform.

## Frameworks and libraries

### Backend

- **Python** contains the domain and workflow logic.
- **FastAPI** exposes JSON HTTP endpoints and generates the interactive Swagger
  page at `/docs`.
- **Pydantic v2** validates request data and rejects unexpected model fields.
- **SQLAlchemy 2** manages database connections and SQL execution.
- **SQLite** is the local data store. The schema includes request/workflow,
  supplier, pricing, approval, mock ERP, budget, and audit records.
- **PyYAML** reads the procurement policy from
  `policies/procurement_v1.yaml`.
- **python-ulid** supplies identifiers for workflow records.

### Frontend

- **React** renders the procurement console and manages its interactive state.
- **Vite** serves the frontend during development and builds production static
  assets.
- The frontend calls FastAPI over HTTP. CORS is enabled for local Vite URLs.

### Tests and tooling

- **pytest** runs the backend tests.
- **Hypothesis** generates money-calculation inputs for property-style testing.
- **Ruff** checks Python formatting and lint.

## How the workflow works

The flow is controlled by backend code, not selected dynamically by an AI agent.
The workflow state is stored in SQLite and the request advances through these
steps:

```text
RECEIVED
  → POLICY_PRECHECK
  → SUPPLIER_VERIFICATION
  → PRICING
  → PO_DRAFTING
  → POLICY_FINAL
  → AWAITING_APPROVAL (when required)
  → PRECOMMIT_CHECK
  → COMMITTING
  → COMPLETED
```

Invalid or denied requests end in a rejection state. Approvals can be accepted or
rejected from the console. The final mock ERP operation records an order and
reserves budget. A per-request audit log records transitions and human decisions;
the audit verification endpoint recalculates the hash chain.

### Request intake

`POST /requests` accepts requester, cost center, SKU, quantity, urgency, optional
need-by date, and optional justification. Clients must provide an
`Idempotency-Key` header. The API validates the body, persists the request, then
drives the deterministic workflow until it reaches a waiting or terminal state.

### Policy and supplier data

Policy values are loaded from `policies/procurement_v1.yaml`. The backend performs
precheck and final policy evaluation. It checks seeded supplier records, supplier
documents, sanctions screenings, active contract dates, and quantity price tiers.
Amounts use integer representations, not binary floating-point arithmetic.

### Approval

The approval queue presents pending approval records. An approval is tied to a
specific draft hash and has a required tier and expiration timestamp. The backend
checks the approver tier, separation of duties, scope, decision, and hash before
recording a decision.

The current frontend uses the seeded demo approver `u_dir` for convenience.
Passing an approver ID is **not authentication**. A real deployment must derive
the approver identity from a trusted authentication layer rather than accepting
an arbitrary ID from a client.

### Mock ERP

The mock ERP code checks the draft line totals and authorization, conditionally
reserves budget, and records the purchase order and ledger reservation. This
simulates an integration boundary; it does not contact a real ERP.

### LLM boundary

There is no live LLM configured or called by the current application. The
`src/p2p/llm/` package contains a fake interface and a basic numeric guard, but
the purchase workflow does not depend on generated text. Policy decisions,
approval checks, and state transitions remain deterministic.

## Using the React console

Run the backend and frontend in two terminals from the repository root.

### Backend terminal

```powershell
.\.venv\Scripts\Activate.ps1
$env:PYTHONPATH = "src"
python -m uvicorn p2p.main:app --reload
```

### Frontend terminal

```powershell
cd frontend
npm install
npm run dev
```

Browse to `http://127.0.0.1:5173`.

The console currently provides:

- Purchase request submission with demo requester, cost center, SKU, quantity,
  urgency, and justification fields.
- A pending approval list with approve and reject actions.
- Request status display and audit event timeline.
- Audit hash-chain verification display.
- Request cancellation.
- A manual approval-expiry sweep.
- A backend health indicator.

The UI is a testing/demo interface; it does not provide user login, roles, or a
complete administrator experience.

## API route summary

| Route | Description |
|---|---|
| `GET /health` | Check whether the backend is available |
| `POST /requests` | Submit a purchase request |
| `GET /requests/{request_id}` | Read request and state |
| `GET /requests/{request_id}/audit` | Read audit events |
| `GET /requests/{request_id}/audit/verify` | Verify audit hashes |
| `GET /approvals` | List approvals |
| `POST /approvals/{approval_id}/decision` | Record an approval decision |
| `POST /requests/{request_id}/cancel` | Cancel a request |
| `POST /admin/sweep` | Expire pending approvals past their deadlines |

Full schemas and interactive API calls are available at
`http://127.0.0.1:8000/docs`.

## Repository map

```text
pyproject.toml                 Python package and tooling configuration
policies/procurement_v1.yaml   Local procurement policy
src/p2p/main.py                FastAPI routes and app setup
src/p2p/config.py              Application settings
src/p2p/domain/                Request models, states, clock, and money helpers
src/p2p/workflow/              Request runner and approval logic
src/p2p/policy/                Policy loading and decision functions
src/p2p/db/                    Database schema, session, demo data
src/p2p/audit/                 Hash-chained audit writer and verifier
src/p2p/erp/                   Mock ERP and budget reservation
src/p2p/llm/                   Non-live LLM stubs
frontend/                       React + Vite interface
tests/                          Backend unit and API tests
```

## Test and build

From the root directory:

```powershell
$env:PYTHONPATH = "src"
python -m pytest -q
python -m ruff check src tests
cd frontend
npm run build
```

## Current implementation boundaries

This repository implements a useful end-to-end **demo path**, but it does not
implement every feature described in the original design plan. Specifically:

- SQLite is the supported runtime configuration; PostgreSQL portability and
  Alembic migration workflows have not been completed.
- Demo users, suppliers, catalog, contracts, exchange rates, and budget are
  seeded locally.
- Authentication and authorization identity are not integrated with an identity
  provider.
- There is no live LLM adapter, free-text extraction flow, or LLM summarization.
- The React app is focused on local testing, not production deployment.
- Some advanced design-plan concerns such as durable worker leases, PostgreSQL
  concurrency locks, complete split-PO aggregation, supplier remediation and
  repricing paths, replay tooling, and a full adversarial evaluation suite are
  not yet implemented.

These boundaries matter: the app should be treated as a functional prototype for
demonstrating the architecture and exercising the happy path, not as a system
ready to authorize real spending.
