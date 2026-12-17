# 0012. Serve the web chat from a FastAPI container with state in Redis

- Status: Accepted
- Date: 2026-12-17

## Context

The browser widget needs one backend that owns the conversation session, validates and
rate-limits input, adds the trusted date context and relays the turn to the Foundry agent.
Until now that was `web/test_client/server.py`: a `http.server` script with sessions and
rate-limit counters in process memory, no tests, synchronous calls, and a broken import path.
In-memory state means one process only: a second replica, a restart or a scale-to-zero loses
every conversation and resets every limit. It also had no streaming, so the customer stared
at "Thinking…" for the whole agent turn (several seconds when tools run).

The production web frontend comes next and needs a stable, versioned contract to build on,
and a way to run without Azure while it is designed.

## Decision

- A separate service, `chat-api/`, built with FastAPI and run by uvicorn. It is a uv workspace
  member with its own dependencies and the repository's single `uv.lock`; the Functions app
  does not import it and its `requirements.txt` is unchanged.
- Versioned routes: `POST /api/v1/chat` (JSON) and `POST /api/v1/chat/stream` (Server-Sent
  Events: `session`, `delta`, `done` or `error`). Both share one validation, session and
  rate-limit path; the stream only starts once every check passed, so errors stay plain JSON.
- All state in Redis with a TTL: the session's `previous_response_id` (24 h idle), a per-session
  turn lock (`SET NX EX`, released by a compare-and-delete script) and fixed-window rate-limit
  counters per session and per hashed client address. Any replica serves any request.
- The agent sits behind a small async interface with two implementations: Foundry (Responses
  API, managed identity, one retry, explicit timeout) and a scripted local agent for frontend
  work. Settings refuse the scripted agent, in-process state and the test page outside `local`.
- One container image (`chat-api/Dockerfile`): two stages, `uv sync --frozen` in the build
  stage, only the virtual environment in the runtime stage, base images pinned by digest,
  uid 10001, read-only root filesystem friendly, `HEALTHCHECK` on `/healthz`.
  `docker compose up` runs it with Redis and the test page.
- `/healthz` is liveness and checks nothing else; `/readyz` is readiness and checks Redis.
- CI builds the image through compose and smoke-tests the running container on every pull
  request, and runs the state contract tests against a real Redis service container.

Hosting in Azure (Container Apps, registry, managed Redis) is a separate change with its own
cost review; nothing in this decision provisions Azure resources.

## Alternatives considered

- Keep `http.server` and harden it — no async I/O for streaming, no request validation or
  OpenAPI, and every production concern (CORS, limits, probes) would be hand-written.
- Add HTTP routes to the Functions app — Flex Consumption HTTP streaming and long-lived
  connections are a poor fit, and it would mix the public, anonymous chat surface with the
  MCP and webhook surface that has its own keys and identity.
- Sessions in a signed cookie instead of Redis — removes Redis for sessions, but the per-session
  lock and the rate limits still need shared state, and a cookie cannot be revoked server-side.
- Table Storage for state — already provisioned, but no atomic counters with expiry and higher
  latency per turn; rate limiting would need optimistic-concurrency loops.
- WebSockets instead of SSE — two-way is not needed (one request, one streamed answer), and SSE
  over a normal POST passes through proxies and ingress without extra configuration.
- Sliding-window or token-bucket limits — smoother, but the fixed window is one atomic
  `INCR` + `EXPIRE` and allows at most twice the limit at a window edge, which is acceptable
  for abuse protection at 20 messages per 5 minutes.
- Running uvicorn with several workers per container — the platform scales replicas; one
  process per container keeps memory predictable and signals simple.

## Consequences

- The chat can scale horizontally and survive restarts; Redis becomes a runtime dependency
  (readiness fails without it, liveness does not, so an outage drains traffic instead of
  restart-looping replicas).
- The frontend can be built against `docker compose up` with no Azure account or model cost.
- `web/INTEGRATION.md` is now the contract of a real, tested service. Breaking changes go to
  `/api/v2`.
- The client address used for rate limits is only right when uvicorn trusts the proxy in front
  (`FORWARDED_ALLOW_IPS`); the hosting change must set it.
- Image vulnerability scanning is not part of this change. It belongs with the registry in the
  hosting change, where the scanner and its supply chain can be chosen deliberately.
- The test page is served by the chat API in local mode only; `web/test_client/server.py` is gone.
