# Website integration contract — Nexroza chat widget

The browser widget talks to one service: the chat API in [`chat-api/`](../chat-api/README.md).
This document is the contract between them. The website in [`site/`](site/README.md)
implements it; `test_client/` is a minimal test page for the JSON route.

## Topology (no secrets in the browser)

```
browser widget  --HTTPS-->  chat API (FastAPI container)  --Entra token-->  Foundry Responses API (agent)
                              │ sessions, rate limits                           |
                              └ Redis                                           v  MCP + x-functions-key (held in Foundry)
                                                                          Azure Functions MCP server
```

* The browser talks **only** to the chat API. It never sees Foundry
  endpoints, model keys, the MCP URL/key, SMS credentials, or internal IDs.
* The chat API authenticates to Foundry with a **Microsoft Entra identity**
  (managed identity in Azure, `az login` on a developer machine) that has the
  **Azure AI User** role on the Foundry project. No API keys.

## Routes

Both chat routes take the same JSON body (`Content-Type: application/json`, at most 16 KB):

```json
{ "session_id": "<server-issued; omit on the first turn>", "message": "<1..1000 chars>", "website": "" }
```

`website` is a honeypot: real browsers leave it empty. A `session_id` the server did not
issue, or one that expired (24 h idle), starts a new session; always keep the id from the latest response.

### `POST /api/v1/chat` — whole reply as JSON

```json
{ "status": "ok", "session_id": "…", "reply": "<agent text, at most 4000 chars>" }
```

| HTTP | `status` | Meaning | Widget behaviour |
| --- | --- | --- | --- |
| 200 | `ok` | Agent reply | Show `reply` as text |
| 200 | `filtered` | The content filter rejected the turn | Show `reply` (asks to rephrase) |
| 400 | `invalid` | Empty, too long, or honeypot filled | Show `reply`, keep the text in the box |
| 409 | `busy` | A turn for this session is still running | Wait for the running answer |
| 413 / 411 | `invalid` | Body too large / no `Content-Length` | Same as 400 |
| 429 | `rate_limited` | Too many messages (per session and per client) | Disable send for `retry_after_seconds` (also in `Retry-After`) |
| 429 | `daily_limit` | The deployment's daily turn cap is used up (public demo) | Show `reply`; sending works again after midnight UTC |
| 503 | `unavailable` | Agent failed or timed out | Show `reply`, offer retry; the conversation is unchanged |

Every non-2xx body has the same shape (`status`, `reply`, and `session_id` once one exists).
Every response carries `X-Request-ID` (send your own, 8–64 of `A-Za-z0-9._-`, to correlate).

### `POST /api/v1/chat/stream` — reply as Server-Sent Events

Checks run before the stream starts: if one fails, the response is the JSON error above, not a stream.
Otherwise `200 text/event-stream` with these events, each `data` a JSON object:

| Event | Data | When |
| --- | --- | --- |
| `session` | `{"session_id": "…"}` | First, always |
| `delta` | `{"text": "…"}` | Zero or more; append in order |
| `done` | `{"status": "ok"}` | The turn completed and was saved |
| `error` | `{"status": "filtered" \| "unavailable", "reply": "…"}` | The turn failed; replace the partial text with `reply` |

Use `fetch` with a streamed body reader (the browser `EventSource` API cannot send a POST body).
A stream that ends without `done` or `error` (connection lost) means the turn was not saved.

### `GET /api/v1/info` — who is answering

`{"agent": "live"}` for the Foundry agent, `{"agent": "scripted"}` for test replies. The page must label
scripted replies as simulated.

### Health

`GET /healthz` (process up) and `GET /readyz` (Redis reachable) for the platform's probes.

## What the chat API does for every turn

1. **Session**: issues a random 256-bit `session_id` and keeps the Foundry
   `previous_response_id` for it in Redis with a 24 h idle TTL. One turn per session
   at a time (a lock in Redis), so two tabs cannot fork the conversation.
2. **Date context**: prepends `Current Toronto date: YYYY-MM-DD` (America/Toronto)
   to every user turn; the agent relies on it for "today/tomorrow".
3. **Calls Foundry**: `responses.create(input=[…], previous_response_id=…,
   extra_body={"agent_reference": {"name": "Plumbing-Service-Coordinator", "type": "agent_reference"}})`.
4. **Validation**: strips control characters, trims, caps at 1000 chars. Never forwards
   headers, cookies or addresses to the agent.
5. **Rate limiting**: 20 messages per 5 minutes per session and per client address
   (fixed windows in Redis); `429` with the seconds to wait.
6. **Errors**: maps Foundry failures and content-filter rejections to the friendly
   statuses above; never returns exception text.
7. **Logging**: request id, session id prefix, status, latency, error class only.
   Never message bodies (they contain names, phones and addresses).
8. **CORS**: only the origins in `CHAT_ALLOWED_ORIGINS`; no cookies or credentials.

## Widget (browser)

* Mobile-first, fixed bottom-right launcher, full-screen sheet on phones.
* States: idle, sending (spinner, input disabled), error (retry), offline.
* Shows a **privacy/consent notice** before the first message: what is
  collected (name, phone, address, issue), why (to dispatch a technician),
  that SMS may be used to contact technicians, and a link to the privacy policy.
* Renders the **tracking reference** prominently when the agent returns one
  (regex `NX-[A-Z0-9]{8,16}`) with a "check status" shortcut that pre-fills
  "What's the status of NX-…? My phone ends in ____".
* Never renders raw HTML from the model (text only), max 4 KB per reply.

## Customer-facing flow the widget must support

1. Safety questions → 2. details → 3. "request submitted, reference NX-…" →
(later) 4. status check with reference + phone → 5. proposed time → 6. "yes"
→ 7. confirmation text. Steps 3→4 may be minutes to an hour apart; the
widget must not block or poll — the customer returns and asks for status.

## What the website must NOT do

* No Microsoft sign-in for customers, no Entra/MSAL in the browser.
* No direct calls to the MCP endpoint, Foundry, Graph, or SMS provider.
* No storage of customer message content in browser storage beyond the
  current session.
