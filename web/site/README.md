# Website

The public page: a chat with the receptionist, and what happens around it. React, TypeScript and Vite; the
build is a folder of static files. It talks only to the [chat API](../../chat-api/README.md) and follows
[INTEGRATION.md](../INTEGRATION.md). Design: [ADR 0015](../../docs/adr/0015-website-and-simulated-booking.md).

It asks the API who is answering (`GET /api/v1/info`) and shows one of two layouts:

| Server | What the page shows |
|---|---|
| Chat API with the live agent | The chat, a privacy notice before the first message, and what happens next |
| Simulated booking (`demo/run.py`) | The chat, the technician's phone and the calendars, labelled "Simulation" |

## Run it

Needs Node.js 22.12 or later. From the repository root:

```bash
npm --prefix web/site ci
npm --prefix web/site run build

# Simulated booking: http://localhost:8788
uv run demo/run.py

# Live agent (uses your `az login`): http://localhost:8787
CHAT_FOUNDRY_PROJECT_ENDPOINT=https://<account>.services.ai.azure.com/api/projects/<project> \
CHAT_TEST_CLIENT_DIR=web/site/dist \
uv run uvicorn chat_api.main:create --factory --port 8787
```

`npm run dev` serves the page with hot reload on port 5173 and passes `/api` to the simulated booking; set
`API_URL=http://localhost:8787` to use the chat API instead.

## Tests

```bash
npm test            # stream parsing and error handling
npx playwright install chromium   # once
npm run e2e         # whole bookings at desktop and phone size, with accessibility checks (WCAG 2.2 AA rules in axe)
```
