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

Before commit, the backend revalidates the selected supplier, documentation,
sanctions screening, quote expiry, contract price, FX rate, budget, and current
policy tier. If the quote has expired or changed, it creates a new draft and
requires approval for that exact draft. A price decrease can carry forward an
unexpired approval only when the supplier is unchanged and the approved total
still covers the new amount; an increase requires fresh approval.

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
reserves budget, and records the purchase order and ledger reservation in its
own database transaction. A stable idempotency key lets the workflow recover
when the ERP commit succeeded but the response was lost. This simulates an
integration boundary; it does not contact a real ERP.

### LLM boundary

The `LLMPort` protocol, deterministic fake, optional Anthropic adapter, and
numeric guard are isolated in `src/p2p/llm/`. The
`POST /requests/extract` endpoint returns a validated preview from free text;
it never submits a request automatically, and the requester must review the
fields before submitting the form. Ambiguous or invalid model output asks for
clarification. Each preview is recorded as an `LLM_OUTPUT` audit event and can
be verified through `GET /llm/extractions/{extraction_id}/audit`.

The `POST /requests/{request_id}/advisory-summary` endpoint can use the
configured provider to produce narrative text. Its output is guarded, stored as
narrative, and written to the audit trail; it cannot change request fields,
policy decisions, approval checks, or state transitions. The default provider
is the deterministic fake. Anthropic is optional and requires separate
configuration.

### Tools and evaluation

The workflow exposes catalog, supplier verification, pricing, PO drafting,
policy, and ERP operations through typed tool contracts. Tool calls are audited
and persisted with input hashes; successful results can be replayed for the same
inputs. Reference-data revisions are included in cache inputs where stale data
would be unsafe.

`evals/scenarios.yaml` drives fresh-database scenarios with an injected clock.
The evaluation oracle checks PO authorization, approval tier and amount,
duplicate POs, budget/ledger reserve consistency, audit-chain validity, and
supplier evidence at ERP commit. Scenarios cover idempotent replay, invalid and
duplicate requests, prompt-injection text, missing supplier documents, price
drift, expired quotes and approvals, budget denial, stale draft hashes,
separation of duties, supplier sanctions changes, and split-spend aggregation.

## Using the React console

Run the backend and frontend in two terminals from the repository root.

### Backend terminal

```powershell
.\.venv\Scripts\Activate.ps1
$env:PYTHONPATH = "src"
python -m uvicorn p2p.main:app --reload
```

PostgreSQL is optional; the default is SQLite. Install the PostgreSQL driver
extra and configure `DATABASE_URL` locally before startup:

```powershell
python -m pip install -e ".[postgres]"
$env:DATABASE_URL = "postgresql+psycopg://USER:PASSWORD@HOST:5432/DATABASE"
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
| `POST /requests/extract` | Return a user-confirmed preview of request fields extracted from free text |
| `GET /llm/extractions/{extraction_id}/audit` | Read and verify a request extraction trace |
| `POST /requests` | Submit a purchase request |
| `GET /requests` | List recent requests within the caller's role scope |
| `GET /requests/{request_id}` | Read request and state |
| `GET /requests/{request_id}/audit` | Read audit events |
| `GET /requests/{request_id}/audit/verify` | Verify audit hashes |
| `GET /approvals` | List approvals |
| `POST /approvals/{approval_id}/decision` | Record an approval decision |
| `POST /requests/{request_id}/cancel` | Cancel a request |
| `POST /requests/{request_id}/advisory-summary` | Generate an audited narrative-only summary |
| `POST /admin/sweep` | Expire approvals/remediations and retry due ERP commits |
| `POST /admin/suppliers/{supplier_id}/remediation` | Recheck blocked supplier requests |

Full schemas and interactive API calls are available at
`http://127.0.0.1:8000/docs`.

## Repository map

```text
pyproject.toml                 Python package and tooling configuration
policies/procurement_v1.yaml   Local procurement policy
src/p2p/main.py                FastAPI routes and app setup
src/p2p/config.py              Application settings
src/p2p/domain/                Request models, states, clock, and money helpers
src/p2p/workflow/              Request runner, step dispatch, and approvals
src/p2p/policy/                Policy loading and decision functions
src/p2p/db/                    Database schema, session, demo data
src/p2p/audit/                 Hash-chained audit writer and verifier
src/p2p/erp/                   Mock ERP and budget reservation
src/p2p/tools/                 Typed tool contracts, registry, implementations
src/p2p/llm/                   Advisory LLM port, fake, optional adapter, guard
frontend/                       React + Vite interface
tests/                          Backend unit and API tests
evals/                          YAML scenarios and global invariant oracle
```

## Test and build

From the root directory:

```powershell
$env:PYTHONPATH = "src"
python -m pytest -q
python -m pytest tests/test_eval_scenarios.py -q
python -m ruff check src tests migrations evals
cd frontend
npm run build
```

To run the optional PostgreSQL migration/lock integration test, configure
`P2P_TEST_POSTGRES_URL` to a disposable PostgreSQL database using
`postgresql+psycopg://`, then run:

```powershell
python -m pytest tests/test_postgres_integration.py -q
```

The test creates and drops a unique schema in that database. Without the
environment variable it is skipped; mock-dialect DDL tests do not substitute
for running this live integration test.

## Implementation status and boundaries

The local demo now includes the major M1-M6 building blocks: typed domain and
policy rules; persisted workflow and Alembic migrations; FastAPI routes and the
React console; a mock ERP with idempotent PO creation and budget ledger;
an advisory-only LLM boundary; and a YAML scenario runner with global invariant
checks. The SQLite migration chain has been exercised through upgrade,
downgrade, and re-upgrade, and the Python suite and production frontend build
are runnable.

This is not a claim of full production or database-portability completion:

- SQLite is the only database exercised end to end in the current environment.
  PostgreSQL has an opt-in migration, seed, and advisory-lock integration test,
  but it has not run without an authorized PostgreSQL test URL.
- SQLite writer-lock serialization and split-spend aggregation across
  awaiting-approval requests are covered by regression tests. PostgreSQL
  transaction and concurrency behavior still needs live execution.
- State-specific business logic now lives in dedicated handler functions, with
  typed `StepResult` values and centralized transition application. The handlers
  remain in `workflow/runner.py`; moving them into a separately packaged module
  is organizational cleanup, not a workflow behavior gap.
- The evaluation matrix is meaningful but finite; it does not exhaustively test
  crash points, concurrent approval/commit races, or every tampering scenario.
- Demo users, suppliers, catalog, contracts, exchange rates, and budget are
  seeded locally. Authentication is not integrated with a trusted identity
  provider.
- The optional Anthropic adapter is not enabled by default; summaries are
  advisory and are not natural-language request extraction for the workflow.
- The React app is focused on local testing, not production deployment.

Overall alignment is best described as **substantially implemented for the
SQLite demo path, with the remaining gaps concentrated in live
PostgreSQL/concurrency validation, exhaustive fault testing, and production
identity/integration**. The project is a functional architecture prototype,
not a system ready to authorize real spending.
