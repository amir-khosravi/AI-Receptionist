<div align="center">

<img src="docs/hero.svg" alt="AI Receptionist — animated overview" width="100%">

# AI Receptionist

**An AI receptionist for service businesses that actually books the job.**
Website chat → safety check → live technician calendars → SMS to the technician → customer confirms → appointment lands in Outlook. Fully asynchronous, fully audited, zero customer sign-in.

[![CI](https://github.com/amir-khosravi/AI-Receptionist/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/amir-khosravi/AI-Receptionist/actions/workflows/ci.yml)
[![Security](https://github.com/amir-khosravi/AI-Receptionist/actions/workflows/security.yml/badge.svg?branch=main)](https://github.com/amir-khosravi/AI-Receptionist/actions/workflows/security.yml)
[![Azure Functions](https://img.shields.io/badge/Azure%20Functions-Flex%20Consumption-0078D4?logo=azurefunctions&logoColor=white)](https://learn.microsoft.com/azure/azure-functions/)
[![Microsoft Foundry](https://img.shields.io/badge/Microsoft%20Foundry-Agent%20Service-5E5CE6?logo=microsoft&logoColor=white)](https://learn.microsoft.com/azure/ai-foundry/)
[![MCP](https://img.shields.io/badge/MCP-10%20tools-111)](#the-mcp-tools)
[![Python](https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white)](#quick-start)
[![uv](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json)](https://github.com/astral-sh/uv)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Checked with mypy](https://img.shields.io/badge/types-mypy-2a6db2)](https://mypy-lang.org/)
[![Last commit](https://img.shields.io/github/last-commit/amir-khosravi/AI-Receptionist?color=4f8cff)](https://github.com/amir-khosravi/AI-Receptionist/commits/main)
[![License](https://img.shields.io/badge/license-MIT-lightgrey)](LICENSE.md)

</div>

> **Background:** This project was built by Amirreza Khosravi as the first version of an AI customer-service assistant for a friend planning a consulting business for field-service companies (plumbing, electrical, HVAC, repair). It is shared here with his permission.

---

## Why this exists

Every plumber, electrician and HVAC company loses jobs the same way: the phone rings while the technician is under a sink, the website form goes to an inbox nobody checks, and the customer books the next company that answers. This project turns a website chat widget into a **24/7 receptionist that dispatches real technicians** — reading their real calendars, texting them, and confirming with the customer — while the business owner does nothing but keep their Outlook calendar up to date.

This is a reference implementation for field-service businesses such as plumbing, electrical, HVAC and appliance repair. It is currently set up for Eastern Time and Canadian postal codes; adapting it to another region means changing the timezone and the service-area matching (`backend/receptionist/util.py`, `backend/receptionist/matching.py`).

## What a customer sees (real transcript from the end-to-end test)

> **Customer:** My gas water heater is leaking in Scarborough. I need someone today after 4 PM.
> **Assistant:** Thanks — a few safety questions first. 1) Do you smell gas or hear hissing near the water heater? If yes, leave the building, don't operate switches, call your gas utility emergency line or 911 from outside… 2) Any active flooding or water near electrical outlets? …
> **Customer:** No gas smell, no flooding — just dripping from the bottom of the tank. Tomorrow after 4 PM works.
> **Customer:** My name is Sam Tester, phone 416‑555‑0177, 25 Test Road, Scarborough, M1B 2K3. Yes, text me updates.
> **Assistant:** Request submitted. A technician (Michael) is being contacted by SMS to confirm an appointment on 2026‑09‑14 between 4:00 PM and 8:00 PM. **Tracking reference: NX‑QWL6A99EPNOR.** Confirmation will follow once he replies.
>
> *(Michael texts back "I can do 5:30 PM". Later…)*
>
> **Customer:** Any update on NX‑QWL6A99EPNOR? My phone ends in 0000.
> **Assistant:** Sorry — I couldn't find a request with that reference + phone.
> **Customer:** Sorry, my number is 416‑555‑0177.
> **Assistant:** Michael proposed **Monday September 14 at 5:30 PM**. Do you confirm?
> **Customer:** Yes, 5:30 works.
> **Assistant:** Done — your booking is confirmed. Technician: Michael · Monday September 14 at 5:30 PM.

Behind that last line an Outlook event was created in Michael's calendar and the request moved to `confirmed` — and only then did the assistant say "confirmed".

## How it works

```mermaid
flowchart LR
    W[🌐 Website chat widget<br/>no login] -->|HTTPS| B[Website backend<br/>session · rate limit]
    B -->|Entra identity| A[🤖 Foundry Agent<br/>gpt‑5‑mini · safety check · intake]
    A -->|MCP + system key| F[⚡ Azure Functions MCP server<br/>10 tools]
    F --> T[(Table Storage<br/>requests · audit · idempotency)]
    F -->|calendarView / create event| O[📅 Outlook calendars<br/>owner token, silent refresh]
    F -->|queue sms‑outbound| S[📱 SMS provider<br/>Twilio · ACS · mock]
    S -->|signed webhook| F
    F -->|queue sms‑inbound| T
    E[⏱ expiry timer<br/>timeout → next technician] --> T
```

```mermaid
sequenceDiagram
    autonumber
    participant C as Customer
    participant AG as Foundry Agent
    participant MCP as MCP server
    participant Q as Queues
    participant TECH as Technician (SMS)
    participant CAL as Outlook
    C->>AG: "Water heater leaking, after 4 PM"
    AG->>C: Safety check, collect name / phone / address
    AG->>MCP: create_service_request → NX‑ref
    AG->>MCP: find_matching_technicians (skill · area · schedule · live calendar)
    AG->>MCP: send_technician_request (returns immediately)
    MCP->>Q: sms‑outbound
    Q->>TECH: "Nexroza job ABCD: Water heaters in M1B, Mon 4–8 PM. Reply YES / a time / NO"
    AG->>C: "Submitted — reference NX‑…, confirmation follows"
    TECH-->>MCP: "I can do 5:30 PM" (signed webhook → sms‑inbound)
    MCP->>CAL: tentative hold 5:30–7:30 PM
    MCP->>C: SMS (with consent): "Michael can come Mon at 5:30 PM"
    C->>AG: "Status of NX‑…? phone ends 0177"
    AG->>MCP: get_service_request_status → proposed 5:30 PM
    C->>AG: "Yes"
    AG->>MCP: confirm_booking (lease → re‑check calendar → hold becomes the booking)
    MCP->>CAL: hold turned into the event (idempotent)
    AG->>C: "Confirmed: Michael, Mon 5:30 PM"
```

```mermaid
stateDiagram-v2
    [*] --> new
    new --> matching
    matching --> awaiting_technician: SMS queued (emergency: 2 at once)
    awaiting_technician --> technician_proposed_time: reply "YES" / "5:30 PM" → calendar hold
    awaiting_technician --> technician_declined: reply "NO"
    awaiting_technician --> technician_timed_out: no reply (30 min, emergency 5)
    technician_declined --> awaiting_technician: next technician (calendar re‑checked)
    technician_timed_out --> awaiting_technician: next technician (calendar re‑checked)
    technician_declined --> failed: nobody left
    technician_timed_out --> failed: nobody left
    technician_proposed_time --> awaiting_customer_confirmation: shown / texted to customer
    awaiting_customer_confirmation --> confirming: customer accepts → lease taken
    confirming --> confirmed: hold becomes the Outlook booking
    confirming --> awaiting_customer_confirmation: Graph error or lease ran out → retry
    confirming --> awaiting_technician: slot taken → ask for another time
    awaiting_customer_confirmation --> awaiting_technician: customer declines → ask again
    awaiting_customer_confirmation --> expired: hold ran out (terminal)
    confirmed --> cancelled: cancel_booking
    confirmed --> matching: reschedule_booking
    expired --> [*]
    cancelled --> [*]
    failed --> [*]
```

## The MCP tools

| Tool | What it does |
|---|---|
| `check_availability` | weekly schedule ∧ live Outlook status per technician for a date/window |
| `get_technician_work_status` | `WORKING / OFF / SICK / VACATION / ON_CALL` from calendar events |
| `create_service_request` | validates input, returns a high‑entropy tracking reference (`NX‑…`) |
| `find_matching_technicians` | skill · active · service area (postal FSA) · schedule · calendar · pending load · on‑call fallback |
| `send_technician_request` | queues the SMS and **returns at once** — the agent never waits |
| `get_service_request_status` | reference + callback phone → customer‑safe status and any proposed time |
| `confirm_booking` | short lease (`confirming`), calendar re‑checked, hold turned into the Outlook event exactly once, then — and only then — `confirmed` |
| `cancel_booking` | cancels at any open stage, including a confirmed booking: removes the calendar entry, texts the technician |
| `reschedule_booking` | moves a request or booking to a new window; checks availability **before** releasing the old time |
| `list_technician_calendars` | technicians, skills, calendar presence |

## What makes it production‑grade

- **Asynchronous by design** — no HTTP request or agent run ever waits for a human. Storage queues, signed webhooks, 5‑minute expiry sweeps, automatic fallback to the next technician, poison‑queue handling.
- **Never invents availability** — the agent must call a tool before any availability claim; a tool failure is reported honestly ("live availability couldn't be checked"), never guessed.
- **Says "confirmed" only after Outlook says so, and books exactly once** — confirmation takes a short lease (`confirming`) with an ETag write, re‑checks the calendar, turns the tentative hold into the booking, and gives any Graph create a deterministic `transactionId`, so a retry after a timeout or a crash cannot write a second event. A conflict that appears after the write is settled by a rule both writers apply (the older event keeps the slot). Regression tests stage each interleaving.
- **The customer is pushed, not polled** — with consent, an SMS when a time is proposed, when it is booked, and when it cannot be scheduled; the proposed time is held on the technician's calendar while they decide.
- **Deterministic technician replies** — no LLM reads inbound SMS. The parser takes the last time written, drops negated times, reads a bare hour inside the requested window, understands "tomorrow", and replies with a short clarification text instead of silently waiting (property‑tested with Hypothesis).
- **Security first** — MCP endpoint behind a system key held in a Foundry connection (never in the browser), customers never sign in to Microsoft, tracking references are ~72‑bit random and stored hashed, second factor = callback phone, internal IDs never leave the server, provider webhooks validated (`X‑Twilio‑Signature` / HMAC), phone numbers and message IDs redacted in logs, no PII in alerts or SMS bodies, prompt‑injection hardened (plus Azure prompt shields).
- **Owner authorizes once** — a PKCE public‑client flow (no client secret) stores a refresh token in a private blob; the server refreshes it silently. A 30‑minute heartbeat and Azure Monitor alerts tell you before the customer does.
- **Observable** — status history per request, Application Insights markers (`SERVICE_REQUEST_FAILED`, `SMS_DELIVERY_FAILURE`, `POISON_MESSAGE`, `BOOKING_FAILED`, …), 4 alert rules for ≈ US$2/month.
- **Cheap to run** — Flex Consumption Functions + Table Storage + queues ≈ a few dollars a month; the model is pay‑per‑token.

## Try it without Azure

The website runs on your computer against the real booking code, with scripted replies in place of the AI
agent and with recorded texts and an in-memory calendar in place of Twilio and Outlook. You play both the customer and the
technician. Needs [uv](https://docs.astral.sh/uv/) and Node.js 22 or later:

```bash
npm --prefix web/site ci
npm --prefix web/site run build
uv run demo/run.py                        # http://localhost:8788
```

![The website after a booking: the chat, the technician's phone and the calendars side by side](docs/website.png)

## Quick start

Prerequisites: [uv](https://docs.astral.sh/uv/) (it installs Python 3.13 for you), the Azure CLI and the Azure Developer CLI.

```bash
git clone https://github.com/amir-khosravi/AI-Receptionist
cd AI-Receptionist
uv sync                                   # locked dependencies into .venv
cp deploy.env.example deploy.env          # your resource names (git-ignored)

# 1) infrastructure + function app (azure.yaml is at the repository root)
azd up

# 2) one-time Outlook authorization by the business owner (opens a private browser window)
uv run scripts/authorize_outlook.py

# 3) Foundry: store the MCP key in a project connection and publish the agent
uv run scripts/create_connection.py
az rest --method post --resource https://ai.azure.com \
  --url "https://<foundry-account>.services.ai.azure.com/api/projects/<project>/agents/Plumbing-Service-Coordinator/versions?api-version=2025-11-15-preview" \
  --headers Content-Type=application/json --body @agent/agent-version.json

# 4) talk to it (chat API on the host, real agent; see chat-api/README.md)
CHAT_FOUNDRY_PROJECT_ENDPOINT=<project endpoint> CHAT_TEST_CLIENT_DIR=web/test_client \
  uv run uvicorn chat_api.main:create --factory --port 8787     # http://localhost:8787
```

Full runbook — calendar naming rules, database schema, SMS providers (Twilio / Azure Communication Services / mock), monitoring, troubleshooting, costs: **[docs/OPERATIONS.md](docs/OPERATIONS.md)**. Website integration contract: **[web/INTEGRATION.md](web/INTEGRATION.md)**.

## Development

```bash
uv sync                      # runtime + dev + ops dependency groups
uv run pre-commit install    # ruff, mypy, lock/export checks on every commit
uv run pytest                # unit tests, no Azure access
uv run ruff check . && uv run ruff format --check .
uv run mypy
```

Dependencies live in `pyproject.toml` and are pinned in `uv.lock`; `backend/requirements.txt` is generated from the lock for the Azure Functions build. Why each tooling and design choice was made is recorded in [docs/adr/](docs/adr/).

## Testing

| Layer | Command | Covers |
|---|---|---|
| Unit | `uv run pytest` | validation, state machine, matching, OFF/SICK/VACATION exclusion, ON_CALL fallback, Toronto DST, duplicate webhooks, decline / timeout / fallback, confirmation, Graph failure, concurrency, secure lookup, injection, provider signatures |
| Simulated booking | `uv run pytest demo/tests` | chat → offer by text → reply → hold → confirmation, plus decline, timeout, emergency, cancel |
| Website | `npm test` and `npm run e2e` in `web/site` | stream parsing and error handling; whole bookings in a browser at desktop and phone size, with axe accessibility checks |
| Storage contract | `AZURITE_CONNECTION_STRING=UseDevelopmentStorage=true uv run pytest -m integration` | the in-memory store and real Table Storage (Azurite) behave the same; runs in CI on every pull request |
| Deployed workflow | `uv run scripts/e2e/mcp_workflow.py` | MCP → queues → signed webhook → status → Outlook event |
| Full conversation | `uv run scripts/e2e/conversation.py` | the transcript above, through the real agent |
| Live SMS (hybrid) | `uv run scripts/e2e/twilio_hybrid.py` | one real Twilio SMS + real delivery callback; simulated carrier step; 403 on bad signature; idempotent duplicates |

The `scripts/e2e/` checks call live Azure (and the hybrid one sends a real SMS), so they are scripts you run on purpose, never collected by `pytest`.

## Repository layout

```
backend/     Azure Functions app: function_app.py (triggers) + receptionist/ (workflow, store, graph, sms, matching, replies) + tests/
agent/       Foundry agent definition: instructions.md (the prompt) and agent-version.json (published version)
chat-api/    web chat backend (FastAPI, container): sessions and rate limits in Redis, JSON and streaming routes
web/         the website (site/, React + TypeScript), its contract with the chat API, a bare test page
demo/        simulated booking for local use: the real booking code, scripted replies, nothing sent
infra/       Bicep for azd (Function App, storage, identity, Key Vault, Foundry, chat API on Container Apps, Redis, monitoring & alerts) + env/ dev and prod settings
.github/     CI, security scanning and OIDC deploy workflows (dev, then approved prod)
scripts/     operator tooling (Outlook authorization, Foundry connection, Twilio) and e2e/ live checks
docs/        operations runbook, architecture decision records (adr/), hero animation
```

## Roadmap

- [ ] Customer‑side SMS OTP as the second factor (after a real SMS number is live)
- [x] Customer self‑service cancel / reschedule tool
- [ ] Customer can confirm a proposed time by replying to the SMS
- [x] Key Vault references for provider secrets
- [ ] RAG over pricing, warranty and FAQ policies
- [ ] Multi‑tenant onboarding (one deployment, many businesses)
