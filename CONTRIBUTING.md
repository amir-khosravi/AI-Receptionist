# AI Receptionist

AI receptionist for field-service businesses: a Microsoft Foundry agent talks to
customers and acts only through MCP tools on Azure Functions (Python). Technicians
are contacted by SMS; bookings land in Outlook. Nexroza Plumbing is the fictional
demo client, not the product name.

## Layout
- `backend/`      Azure Functions app: triggers in `function_app.py`, domain in `receptionist/`, unit tests in `tests/`
- `agent/`        agent prompt (`instructions.md`, single source) and the published version JSON
- `chat-api/`     web chat backend (FastAPI container, uv workspace member): `chat_api/` package, `tests/`, `Dockerfile`
- `web/`          `site/` is the website (React, TypeScript, Vite); `INTEGRATION.md` its contract with the chat API; `test_client/` a bare test page
- `demo/`         simulated booking for local use: the chat API with a scripted agent on the real `receptionist` workflow (never deployed)
- `infra/`        Bicep for azd (`azure.yaml` is at the repo root, with the postprovision/postdeploy hooks); `infra/env/*.env` are the dev/prod settings
- `.github/workflows/` CI (`ci.yml`), security scans (`security.yml`), OIDC deploy dev then approved prod (`deploy.yml`)
- `scripts/`      operator tooling; `scripts/e2e/` are live checks against Azure, never unit tests
- `docs/`         `OPERATIONS.md` runbook, `adr/` one record per decision

## Commands (from the repo root)
- `uv sync` — install locked dependencies (Python 3.13 from `.python-version`)
- `uv run pytest` — unit tests (`backend/tests`, `chat-api/tests` and `demo/tests` are collected)
- `uv run ruff check . && uv run ruff format --check .`
- `uv run mypy`
- `uv run pre-commit run --all-files` — everything the commit hook runs
- `az bicep build --file infra/main.bicep` and `az bicep lint --file infra/main.bicep` (CI fails on any warning)
- `AZURITE_CONNECTION_STRING=UseDevelopmentStorage=true uv run pytest -m integration` — store contract tests against Azurite
- `REDIS_TEST_URL=redis://localhost:6379/0 uv run pytest -m integration chat-api/tests` — chat state contract tests against Redis
- `docker compose up --build` — chat API + Redis locally with the scripted agent, test page on http://localhost:8787
- `npm ci && npm run build` in `web/site`, then `uv run demo/run.py` — website with the simulated booking on http://localhost:8788
- In `web/site`: `npm test` (unit), `npm run e2e` (Playwright, starts the simulated booking itself), `npm run dev` (hot reload)

## Rules
- The model proposes, the server decides: every state change and identity check lives in code, never only in the prompt.
- Never block on a human: anything that waits goes through a queue or timer.
- Every state change goes through the state machine in `receptionist/models.py`; add the transition and a test.
- Never log or return full phone numbers, tracking references or message bodies.
- Tests use `MemoryStore`, `FakeGraph` and the injected clock; never call real Azure or send SMS from unit tests.
  Chat API tests use `MemoryState` or fakeredis and a stub agent.
- The browser talks only to the chat API; it holds no booking logic and no secrets.
- The website must always say when replies are simulated (`GET /api/v1/info`), and renders model output as text, never HTML.
- Dependencies: `uv add`, never edit `backend/requirements.txt` (generated from `uv.lock`).
- mypy has a ratchet list in `pyproject.toml`: remove a module once it passes, never add one.
- New decision, new ADR in `docs/adr/` (copy `0000-template.md`).
- Python 3.13, ruff line length 120, type hints on all public functions.
- Work on a branch and open a PR that follows `.github/pull_request_template.md` (What changed, Why, Design notes, How it was checked); never push to `main`.
- Write PRs, commits and ADRs for an engineer reviewing the change: neutral, specific, no references to chat sessions or personal notes.
- Commit as `Amir Khosravi <162892433+amir-khosravi@users.noreply.github.com>`; never rewrite history already on `main`.
- Ask before deploying to Azure, sending a real SMS or anything that costs money.
- The default deployment is the low-cost public `demo` (ADR 0014): keep every traffic-driven cost capped.
- Secrets live in Key Vault and reach the app through Key Vault references; never in app settings, GitHub or `infra/env/*.env`.
- Pin third-party GitHub Actions to a full commit SHA with the version in a comment.
