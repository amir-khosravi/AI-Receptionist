# Chat API

The web chat backend: the only service the browser talks to. It issues and keeps the
conversation session, validates and rate-limits input, adds the trusted date context and
relays each turn to the Foundry agent, as JSON or as a Server-Sent Events stream. It holds no
booking logic; the agent acts only through the MCP tools of the Functions app (`backend/`).

```
browser ──HTTPS──► chat API (FastAPI, container) ──Entra token──► Foundry agent ──MCP──► Functions app
                        │
                        └── Redis: sessions, per-session turn lock, rate-limit counters (all with a TTL)
```

The public contract (routes, statuses, events) is in [web/INTEGRATION.md](../web/INTEGRATION.md).
Design decisions: [ADR 0012](../docs/adr/0012-chat-api-fastapi-container-redis.md).

## Run it

```bash
# Full local stack in containers: chat API + Redis, scripted agent, test page at http://localhost:8787
docker compose up --build

# On the host against the real Foundry agent (uses your `az login`); in-process state, one process
CHAT_FOUNDRY_PROJECT_ENDPOINT=https://<account>.services.ai.azure.com/api/projects/<project> \
CHAT_TEST_CLIENT_DIR=web/test_client \
uv run uvicorn chat_api.main:create --factory --port 8787 --reload

# Same, with the scripted agent (no Azure at all)
CHAT_AGENT=fake CHAT_TEST_CLIENT_DIR=web/test_client uv run uvicorn chat_api.main:create --factory --port 8787
```

To use the website instead of the test page, build it (`npm ci && npm run build` in `web/site`) and set
`CHAT_TEST_CLIENT_DIR=web/site/dist`.

The scripted agent (`CHAT_AGENT=fake`) walks a short fixed conversation that ends with a
tracking reference (`NX-FAKE0001`) and streams word by word, so the frontend can be built and
tested without Azure or model cost. Settings refuse it outside `CHAT_ENVIRONMENT=local`.

## Settings

All from environment variables, validated at startup ([settings.py](chat_api/settings.py)).
None is a secret.

| Variable | Default | Notes |
| --- | --- | --- |
| `CHAT_ENVIRONMENT` | `local` | `local`, `demo`, `dev` or `prod`. Outside `local`, Redis and the real agent are required and the test page is off. |
| `CHAT_AGENT` | `foundry` | `foundry` or `fake` (local only). |
| `CHAT_FOUNDRY_PROJECT_ENDPOINT` | | Required for `foundry`. |
| `CHAT_AGENT_NAME` | `Plumbing-Service-Coordinator` | Published agent name. |
| `CHAT_REDIS_URL` | | Empty: in-process state (one process, local only). |
| `CHAT_ALLOWED_ORIGINS` | | Comma-separated browser origins (the client's website) for CORS. |
| `CHAT_BUSINESS_TIMEZONE` | `America/Toronto` | Date context sent with every turn. |
| `CHAT_RATE_LIMIT_MESSAGES` / `CHAT_RATE_LIMIT_WINDOW_SECONDS` | `20` / `300` | Per session and per client address. |
| `CHAT_DAILY_TURN_LIMIT` | `0` | Agent turns per UTC day across all clients; `0` is off. The public demo uses 100. |
| `CHAT_SESSION_TTL_SECONDS` | `86400` | Idle time before a conversation is forgotten. |
| `CHAT_AGENT_TIMEOUT_SECONDS` | `60` | Upper bound on one agent call. |
| `CHAT_TEST_CLIENT_DIR` | | Serves this folder of static files at `/` (local only): `web/test_client`, or the built website `web/site/dist`. |
| `CHAT_REDIS_AUTH` / `CHAT_REDIS_ENTRA_OBJECT_ID` | `none` / | `entra` signs in to Azure Managed Redis with the managed identity (`AZURE_CLIENT_ID` selects it); the object id is the Redis user name. |
| `CHAT_TRUSTED_PROXY_HOPS` | `0` | Proxies in front that append to `X-Forwarded-For` (Container Apps ingress: `1`). The client address is that many entries from the right; left-hand entries are client-written and ignored. With `0`, behind a proxy every client shares one limit. |

## Container

[Dockerfile](Dockerfile), built from the repository root because `uv.lock` lives there:

- Two stages: `uv sync --frozen` into a virtual environment in the build stage; the runtime stage
  copies only that environment onto the same slim Python base. No uv, compilers or sources at runtime.
- Base images pinned by digest; Dependabot proposes updates.
- Runs as uid 10001, works with a read-only root filesystem, `HEALTHCHECK` on `/healthz`.
- One uvicorn process per container. Scale with replicas: no state is kept in memory.

`/healthz` is liveness (the process answers) and never checks Redis, so a cache outage does not
restart every replica. `/readyz` is readiness and returns 503 when Redis is unreachable.

## Tests

```bash
uv run pytest chat-api/tests                                       # in memory + fakeredis
REDIS_TEST_URL=redis://localhost:6379/0 uv run pytest -m integration chat-api/tests   # a real Redis
```
