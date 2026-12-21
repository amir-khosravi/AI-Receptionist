# 0015. One static website for the live agent, with a simulated booking on the real workflow

- Status: Accepted
- Date: 2026-12-21

## Context

The only page was a test client. The project needs a public page that a visitor understands in a minute
and that works with the live agent. Half of the product is invisible in a chat window: the technician's
text, the held time, the calendar entry. The page also has to run where there is no Azure subscription, for
development, for browser tests and for showing the project offline.

## Decision

- `web/site` is a single static page (React, TypeScript, Vite) that uses the streaming chat route.
- The chat API says who is answering (`GET /api/v1/info`: `live` or `scripted`), and the page labels anything
  scripted as a simulation. The label comes from the server's settings, so a build cannot claim the wrong one.
- `demo/` runs the chat API with a scripted receptionist that calls the **real** `Workflow` methods. Only the
  outside is replaced: Table Storage by `MemoryStore`, Outlook by an in-memory calendar, the SMS carrier by the mock
  provider, the queue triggers by a loop. Its extra routes let the page show and answer the technician's texts,
  and move the clock forward to try a missed deadline.
- `demo/` is local only: it is not in the chat API image, it listens on 127.0.0.1, and settings still refuse
  the scripted agent outside `CHAT_ENVIRONMENT=local`.
- Model output is rendered as text. The page recognises only paragraphs, lists and bold.
- Browser tests run whole bookings against `demo/` at desktop and phone size, with axe checks.

## Alternatives considered

- Simulate the booking in the browser — hostable anywhere, but a second implementation of the rules that
  would drift from the real one and prove nothing about it.
- Server-rendered templates in the chat API — no Node toolchain, but the live chat, phone and calendar views
  share enough state that hand-written DOM code would cost more than it saves.
- Next.js or another server framework — the page has one route and no server-side data.
- Azure Functions Core Tools with Azurite for the local run — closer to the deployed wiring, but heavier
  to install, and it still needs a stand-in for the agent, Outlook and the carrier.

## Consequences

- The repository gains a Node toolchain (lock file, a CI job, Dependabot, CodeQL for TypeScript).
- The scripted receptionist understands patterns, not language. It shows the flow, not the agent's quality.
- The technician and calendar views exist only in the simulation. Showing them for the live agent needs an
  authenticated operator API, because they contain other customers' requests.
- Public hosting of the static files is decided with the deployment. Static hosting separate from the chat API
  would show the page at once while the chat container starts.
