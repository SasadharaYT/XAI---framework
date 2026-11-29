# XAI Human Oversight Framework

This workspace brings together three separate projects: a React dashboard, a
FastAPI backend, and a Python SDK for gating agent actions. They run as separate
processes and communicate over HTTP.

## How the pieces fit together

```text
AI agent application
  └─ Python SDK ── project API key ──> FastAPI backend ──> database
                                         ▲
                                         │ dashboard user session
                                    React frontend
```

For a protected tool call, the SDK sends the action and its context to the
backend. The backend checks the policy for that project and returns one of:

- **allow** — the backend issues an automatic authorization receipt.
- **approval_required** — a reviewer decides in the dashboard.
- **deny** — the operation is blocked without creating an approval.

Before running a protected function, the SDK verifies and consumes the backend's
single-use receipt. A dashboard approval or client-side flag alone is never
authorization to execute.

With execution reporting enabled, the SDK confirms a start report before it
invokes the tool and reports the outcome afterward. The dashboard displays
authorization, tool-reported outcomes, and verification and checkpoint
coverage separately.

## Project layout

The code for each component is in its own nested project directory:

- Frontend: [`XAI-Frontend-main/XAI-Frontend-main`](./XAI-Frontend-main/XAI-Frontend-main/)
- Backend: [`XAI-Backend-main/XAI-Backend-main`](./XAI-Backend-main/XAI-Backend-main/)
- Python SDK: [`XAI-human-oversight-sdk-main/XAI-human-oversight-sdk-main`](./XAI-human-oversight-sdk-main/XAI-human-oversight-sdk-main/)

The frontend is a React, TypeScript, and Vite application. The backend is a
FastAPI service that provides authentication, projects, policies, approvals,
and SDK authorization routes. The SDK is a Python package for integrating
governance into an existing agent application; it does not run the dashboard,
backend, agent, or database.

## Prerequisites

- Python 3.11 or newer
- Node.js and pnpm
- PowerShell on Windows

## Run locally

Keep the backend, frontend, and SDK in separate PowerShell terminals. Run the
commands below from the workspace root.

### 1. Configure and start the backend

```powershell
cd .\XAI-Backend-main\XAI-Backend-main
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
notepad .env
```

In `.env`, replace the example `JWT_SECRET` and `GOVERNANCE_RECEIPT_SECRET`
with random local-development values. The receipt secret must be at least 32
characters and remain the same for all backend workers. Keep `.env` private and
never commit it. The default database is a local SQLite file.

Start the API:

```powershell
python -m uvicorn app.main:app --reload
```

- Health check: <http://localhost:8000/health>
- Interactive API documentation: <http://localhost:8000/docs>

### 2. Start the frontend

In a second terminal:

```powershell
cd .\XAI-Frontend-main\XAI-Frontend-main
pnpm install
Copy-Item .env.example .env.local
pnpm dev
```

Open <http://localhost:5173>. The frontend API base URL defaults to
`http://localhost:8000`; configure it with `VITE_API_BASE_URL` in `.env.local`
if your backend runs elsewhere.

The backend seeds a local demo account: `demo@example.com` /
`DemoPass123`. Use it only for local development. You can also sign up with a
new account. If the project list is empty, create a project in the dashboard.

### 3. Create a policy and SDK credentials

After signing in:

1. Create or select a project.
2. Open that project's **Policy** page and configure rules for the exact action
   names your agent will call. A function named `delete_customer`, for example,
   has the action name `delete_customer`.
3. Open **Agents** and register an agent. Save its returned `agent_id`.
4. On the Agents page, create a project API key and copy it immediately. The
   raw key is displayed only once.

The project API key authenticates SDK requests. The `agent_id` identifies which
agent is acting; it is not a credential. Policy rules are project-specific and
must use a new version whenever they change. If no valid rule matches, the
backend requires human review. See the [policy API guide](./XAI-Backend-main/XAI-Backend-main/docs/project-policy-api.md)
and the [evaluator guide](./XAI-Backend-main/XAI-Backend-main/docs/rule-based-evaluator.md).

### 4. Install and run the SDK example

In a third terminal:

```powershell
cd .\XAI-human-oversight-sdk-main\XAI-human-oversight-sdk-main
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"

$env:GOVERNANCE_API_KEY = "paste-your-project-api-key"
$env:GOVERNANCE_PROJECT_ID = "your-project-id"
$env:GOVERNANCE_AGENT_ID = "your-agent-id"
$env:GOVERNANCE_BASE_URL = "http://localhost:8000"

python .\examples\protected_tool.py
```

If the policy requires approval, the example waits while you review the request
in the dashboard. The protected function runs only after the SDK verifies the
authorization receipt. The
[`protected_tool.py`](./XAI-human-oversight-sdk-main/XAI-human-oversight-sdk-main/examples/protected_tool.py)
example gates a function call; the
[`basic_approval.py`](./XAI-human-oversight-sdk-main/XAI-human-oversight-sdk-main/examples/basic_approval.py)
example shows a manual workflow where your application is responsible for
performing the approved action.

## Work on the code

- **Dashboard UI:** `src/features` in the frontend project contains feature
  pages and API adapters. The shared HTTP client is
  [`client.ts`](./XAI-Frontend-main/XAI-Frontend-main/src/lib/api/client.ts).
- **Backend routes:** start with
  [`main.py`](./XAI-Backend-main/XAI-Backend-main/app/main.py),
  [`governance.py`](./XAI-Backend-main/XAI-Backend-main/app/governance.py),
  and the backend evidence routes.
- **SDK:** the Python package is under
  `src/governance_sdk` in the SDK project.
- **API changes:** update the backend implementation, API contract, SDK
  transport/models, and any affected frontend adapter together. Add or update
  tests for the changed behavior.

Some dashboard sections are placeholders or use demo data; not every screen is
connected to live backend data yet. A few older docs also describe earlier
behavior. For current API behavior and receipt rules, use the
[API contract](./XAI-human-oversight-sdk-main/XAI-human-oversight-sdk-main/docs/api-contract.md)
and the [backend README](./XAI-Backend-main/XAI-Backend-main/README.md).

## Run checks

From the frontend project:

```powershell
pnpm lint
pnpm typecheck
pnpm test
pnpm build
```

From the SDK project:

```powershell
pytest
ruff check .
```

For backend tests, the documented command is
`python -m pytest tests -q -p no:cacheprovider` from the backend project. Install
the test dependencies if they are not already available.

## Security notes

- Never commit `.env` files or put credentials in source code.
- Do not send API keys, passwords, tokens, or other secrets in action parameters
  or metadata.
- Handle governance failures as blocked operations. Never call an unprotected
  fallback after authorization fails.
- SQLite is suitable for local, single-instance development. Use a durable
  shared database for multi-worker or production deployments.

For more detail, see the frontend
[README](./XAI-Frontend-main/XAI-Frontend-main/README.md), backend
[README](./XAI-Backend-main/XAI-Backend-main/README.md), and SDK
[developer guide](./XAI-human-oversight-sdk-main/XAI-human-oversight-sdk-main/docs/developer-guide.md).
