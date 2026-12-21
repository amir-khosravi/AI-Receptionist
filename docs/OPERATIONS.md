# Operations guide

Detailed runbook for AI Receptionist, deployed here for the demo client Nexroza Plumbing. Placeholders like `<function-app>` are your own resource names; put them in `deploy.env` (git-ignored) so the scripts in `scripts/` pick them up. Run every script with `uv run` from the repository root.


A public website chatbot (Microsoft Foundry agent) runs a safety check,
collects the customer's details, creates a **service request**, matches a
qualified technician against the database and the owner's **live Outlook
calendars**, asks the technician by **SMS**, and — after the technician
proposes a time and the customer accepts — books the job in Outlook. The
whole technician round-trip is **asynchronous** (queues + webhook); no
conversation or HTTP request ever waits for a reply. The owner authorizes
Outlook once; customers never sign in to Microsoft.

Built on the [Azure-Samples remote-mcp-functions-python](https://github.com/Azure-Samples/remote-mcp-functions-python)
template; the sample's other apps have been removed.

## Architecture

```
 website          chat API (container)    Microsoft Foundry                Azure Function App <function-app> (Flex, py3.13)
┌────────┐ HTTPS ┌──────────────┐ Entra  ┌───────────────────────┐ MCP+key ┌──────────────────────────────────────────────┐
│ widget │──────►│ /api/v1/chat │───────►│ agent Plumbing-Service │────────►│10 MCP tools ─┐                               │
│(no login)◄─────│ (Redis:      │◄───────│ -Coordinator (gpt-5-   │◄────────│              ▼                               │
└────────┘       │ session,limit│        │ mini) + MCP tool       │         │  receptionist.workflow ─ Table Storage (8 tables)│
                 └──────────────┘        └───────────────────────┘         │       │  ▲                                   │
                                                                            │       ▼  │ queue sms-outbound ─► SMS provider │
   technician phone ◄──── SMS (mock | Twilio | ACS) ◄───────────────────────│  process_sms_outbound      (mock today)      │
   technician reply ────► POST /api/sms/inbound (signature) ─► queue sms-inbound ─► process_sms_inbound ─► proposal stored│
                                                                            │  timers: expire_requests (5 min), heartbeat  │
                                                                            │  Graph (owner token, blob cache) ◄───────────┤
                                                                            └───────────────┬──────────────────────────────┘
                                                                                            ▼  calendarView / create event
                                                                                    owner's Outlook calendars
```

| Component | Value |
|-----------|-------|
| Subscription / RG | `<subscription>` / `rg-nexroza-calendar-mcp` (Canada Central) — real names live in the git-ignored `deploy.env` (see `deploy.env.example`) |
| Function App | `<function-app>` — MCP endpoint `https://<function-app>.azurewebsites.net/runtime/webhooks/mcp` |
| Storage | `<storage-account>`: blob `mcp-auth` (token cache), **Table Storage** (service-request database), **Storage Queues** `sms-outbound`, `sms-inbound` (+ `-poison`); managed identity only |
| SMS | `SMS_PROVIDER=mock` today (fully tested); `twilio` / `acs` implementations ready, awaiting provider approval |
| Entra app (Graph delegated) | `Nexroza Plumbing Calendar MCP`, client id `<graph-client-id>`, public client + PKCE, **no client secret**, permissions `User.Read`, `Calendars.ReadWrite` |
| Foundry | account `<foundry-account>` (westus3), project `<foundry-project>`, agent `Plumbing-Service-Coordinator` (v5: 10 tools), connection `nexroza-calendar-mcp` |
| Monitoring | App Insights `appi-<token>`, action group `ag-nexroza-calendar`, 4 alert rules (`infra/monitoring.bicep`) |

## Calendar naming and technician status rules

The owner's Outlook must contain calendars with **exactly** these names
(matched by name, case-sensitive):

| Calendar | Technician | Skill code |
|----------|-----------|-----------|
| `John - Plumbing` | John | `general_plumbing` |
| `Sara - Drain Services` | Sara | `drain_services` |
| `Michael - Water Heaters` | Michael | `water_heaters` |

For a requested date (Toronto local midnight → next midnight, 23/25 h on DST
days), the status is derived from event **subjects** that *start* with a
keyword (case-insensitive):

| Subject starts with | Status | Meaning |
|---------------------|--------|---------|
| `OFF`, `VACATION`, `SICK` | that word | unavailable (wins over everything) |
| `ON CALL`, `ON_CALL`, `ON-CALL` | `ON_CALL` | emergency fallback only |
| nothing matching | `WORKING` | available |
| calendar missing | `CALENDAR_NOT_FOUND` | treat as "cannot check" |

Only status events are returned to the agent; other appointments stay
private, and the agent is instructed to say just available / unavailable /
emergency-only.

## Service-request workflow

1. **Safety check** (agent): gas smell → leave + gas utility/911; flooding → shut main valve, emergency; electrical hazard → breaker off, emergency.
2. **Collect** name, callback phone, address + postal code, service type, short issue, preferred date/time window, SMS consent. Nothing else.
3. `create_service_request` → status `new`, returns the **tracking reference** `NX-…` (≈72-bit random, stored hashed).
4. `find_matching_technicians` → skill ∧ active ∧ not opted-out ∧ service area (postal FSA prefix) ∧ weekly schedule overlap ∧ Outlook `WORKING` (`ON_CALL` only when `is_emergency`), never `OFF/SICK/VACATION`; ranked by primary skill, pending load, overlap.
5. `send_technician_request` → re-checks the next candidate's calendar (skips anyone now OFF/SICK/VACATION or fully booked), queues an SMS and returns immediately (`awaiting_technician`, reply deadline 30 min). **Emergency** (`is_emergency`): two technicians are texted at once (`EMERGENCY_FANOUT`), the deadline is 5 min, the SMS starts with `URGENT`, and the owner gets an SMS alert when `OWNER_ALERT_PHONE` is set. The customer gets the reference and "confirmation follows".
6. Queue `sms-outbound` → provider sends *"Nexroza job ABCD: Water heaters in M1B on Mon Sep 14 between 4:00 PM and 8:00 PM. Reply YES, a time (e.g. 5:30 PM), or NO. Reply STOP to opt out."* (no customer PII).
7. Technician replies → provider webhook `POST /api/sms/inbound` (signature validated) → queue `sms-inbound` → interpreted deterministically (`yes` / `5:30 PM` / `after 6` / `no` / `STOP`; last time wins; times outside the window or on another day are not accepted), correlated by reply code or the technician's open offer. An unclear reply gets a clarification SMS (at most `MAX_CLARIFICATIONS`, 2). A usable reply puts a **tentative hold** (`[NX HOLD] …`, show as tentative) on the technician's calendar → `technician_proposed_time`; other technicians holding the same emergency offer are told it is taken; the customer gets an SMS with the time if they consented.
8. Customer returns: `get_service_request_status(reference, phone)` → `awaiting_customer_confirmation` with the proposed time and `hold_expires`.
9. Customer accepts → `confirm_booking(customer_accepts=true)`: lease (`confirming`, ETag write, `CONFIRM_LEASE_SECONDS`) → re-check Outlook (day status + slot conflict, ignoring our own hold) → PATCH the hold into the booking (or create it with a deterministic Graph `transactionId`) → look again for a conflict that appeared meanwhile (the older event keeps the slot) → `confirmed` → customer SMS. A Graph failure hands the request back (`booking_failed`, retry is safe); a taken slot asks the technician for another time (`slot_taken`). The agent never says "confirmed" unless the tool returns `confirmed: true`.
10. `cancel_booking` / `reschedule_booking` (customer-verified): cancel removes the hold or booking through queue `calendar-ops` and texts the technician. Reschedule runs matching for the new window first and changes nothing if nobody can do it (`no_availability`); otherwise it releases the old time, issues a new reply code and offers the job again, the previous technician first.
11. Timer `expire_requests` (every minute): technician timeout → `technician_timed_out` → next candidate; `MAX_TECHNICIAN_ATTEMPTS` exhausted → `failed` (customer texted, office follows up). Hold expiry after `BOOKING_HOLD_HOURS` (emergency `EMERGENCY_HOLD_MINUTES`) → `expired` (terminal; hold deleted; both sides texted). A `confirming` lease that ran out (crashed caller) goes back to `awaiting_customer_confirmation`.

### MCP tools

| Tool | Purpose |
|------|---------|
| `list_technician_calendars` | technicians, skills, calendar presence |
| `get_technician_work_status(date)` | WORKING / OFF / SICK / VACATION / ON_CALL per technician |
| `check_availability(service_type, date, postal_code?, time_from?, time_to?, emergency?)` | schedule + Outlook per technician, no request needed |
| `create_service_request(customer_name, callback_phone, address, postal_code?, service_type, issue, preferred_date, preferred_time_from?, preferred_time_to?, sms_consent?, is_emergency?, idempotency_key?)` | returns `tracking_reference` |
| `find_matching_technicians(tracking_reference, callback_phone)` | ranked candidates + no-match reasons |
| `send_technician_request(tracking_reference, callback_phone, technician_name?)` | queues SMS, returns at once |
| `get_service_request_status(tracking_reference, callback_phone)` | customer view incl. proposed time |
| `confirm_booking(tracking_reference, callback_phone, customer_accepts)` | books in Outlook or asks the technician for another time |
| `cancel_booking(tracking_reference, callback_phone)` | cancels at any open stage, including a confirmed booking |
| `reschedule_booking(tracking_reference, callback_phone, preferred_date, preferred_time_from?, preferred_time_to?)` | moves the request or booking to a new window (availability checked first) |

Every tool that touches a request requires the tracking reference **and** the
callback phone (full or last 4 digits); internal ids are never returned.
Operators can inspect a request with `GET /api/ops/requests/{reference}`
(master key; phone redacted).

### Database (Azure Table Storage, `receptionist/store.py`)

| Table | PK / RK | Contents |
|-------|---------|----------|
| `Technicians` | `technician` / `tech_*` | name, calendar_name, skills[], service_areas[] (FSA prefixes), phone, active, sms_opt_out, weekly_schedule{mon..sun: [[HH:MM,HH:MM]]} |
| `Skills` | `skill` / code | name, keywords[] |
| `ServiceRequests` | `request` / `req_*` | customer fields, service_date, window_start/end, status, tracking_hash, reply_code, candidates[], tried_technicians, skipped_technicians, offered_technicians (open SMS offers), assigned_technician_id, clarifications_sent, proposed_start/end, hold_event_id, expires_at, lease_id, lease_until, booking_id, graph_event_id, idempotency_key, created_at/updated_at (UTC) |
| `RequestEvents` | request_id / ts-seq | kind, from_status, to_status, actor, detail (status history) |
| `SmsMessages` | request_id / id | direction, kind (dispatch / notice), recipient (technician / customer / owner), technician_id, redacted number, provider, provider_message_id, status, error, body (inbound, and outbound notices), intent |
| `Proposals` | request_id / id | technician_id, proposed_start/end, source_message_id, hold_event_id |
| `Bookings` | request_id / id | technician_id, calendar_id, graph_event_id, start/end, cancelled_at, reason |
| `Idempotency` | `idem` / sha256(scope:key) | create retries and inbound provider message ids |

Seed data (`receptionist/seed.py`): John (general_plumbing, water_heaters), Sara
(drain_services, general_plumbing), Michael (water_heaters, general_plumbing);
Toronto FSA prefix `M` (+ `L1` for Sara/Michael); Mon–Sat schedules; phones
are fictional `+1555…` placeholders. Set real numbers with
`POST /api/ops/seed` (master key) body `{"phones": {"tech_john": "+1…"}}`.

### State machine (`receptionist/models.py`)

```
new → matching → awaiting_technician → technician_proposed_time → awaiting_customer_confirmation → confirming → confirmed
                       │  ├─ technician_declined ──┐        (hold on calendar)        │ (declines) ─► awaiting_technician
                       │  └─ technician_timed_out ─┴─► awaiting_technician (next technician) / failed
                       │                              awaiting_customer_confirmation ─(hold expiry)─► expired
                       │                              confirming ─(Graph error / lease ran out)─► awaiting_customer_confirmation
                       │                              confirming ─(slot taken)─► awaiting_technician
                       ├─ confirmed ─► cancelled (cancel_booking) / matching (reschedule_booking)
                       └─ cancelled / failed at any open point
terminal: cancelled, expired, failed
```
Invalid transitions raise `invalid_transition` and are covered by tests.

### SMS providers (`receptionist/sms.py`)

| Provider | Send | Inbound webhook auth | Status |
|----------|------|----------------------|--------|
| `mock` (default) | records + fake id | HMAC-SHA256 header `x-mock-signature` with `SMS_WEBHOOK_SECRET` | fully tested (unit, deployed E2E, Foundry E2E) |
| `twilio` | REST Messages API | `X-Twilio-Signature` (HMAC-SHA1 over URL+params) | implemented, unit-tested signature; needs account/number |
| `acs` | Azure Communication Services SDK | Event Grid `SMSReceived` + `?key=` shared secret, validation handshake handled | implemented; needs ACS resource + toll-free number verification |
| `whatsapp` | Meta WhatsApp Cloud API, free-form text (24-hour window, ADR 0016) | `X-Hub-Signature-256` (HMAC-SHA256 with the app secret); GET handshake with `WHATSAPP_VERIFY_TOKEN` | implemented; settings `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_APP_SECRET`; used by the live local setup, not in Bicep yet |

Twilio **trial** accounts (new "free units" model): the API rejects custom
bodies (error 572006) and only sends one of Twilio's predefined templates from
the console's shared trial number, only to the verified signup number, and
message resources cannot be read back (403); real numbers require an upgrade.
`TWILIO_TRIAL_TEMPLATE=sms_appointment_reminders` is an explicit, test-only
switch that sends the template instead of the dispatch text (logged as
`SMS_TRIAL_TEMPLATE_MODE`); never set it in production. Production needs a
Pay-as-you-go Twilio account with an owned Canadian number (~US$1.15/month)
and `SMS_PROVIDER=twilio`; a Twilio failure is then reported as a failure -
the code never falls back to the mock provider at runtime.

Rules: request id (reply code), service type, approximate area (FSA) and
window only — no customer name/address/phone in SMS; delivery status and
provider message id stored; every inbound message is idempotent by provider
message id; `STOP` sets `sms_opt_out` and re-dispatches pending requests.
Technician consent: technicians are onboarded by the owner and agree to
receive dispatch SMS; customers are not texted in this MVP (`sms_consent` is
stored for future use). For the one controlled live test, set
`SMS_TEST_RECIPIENT_OVERRIDE` (app setting, never in code) so every outbound
SMS goes to the owner-controlled test number, then remove it.

### Async processing

* `send_technician_request` writes an `SmsMessages` attempt (`queued`) and a
  base64 queue message `{request_id, attempt_id}`; the trigger sends once per
  attempt (retries after success are skipped).
* Storage-queue retries: 5 dequeues → `*-poison` queue → `poison_sms_*`
  logs `POISON_MESSAGE` and marks the related request `failed` if it is still
  open (never a confirmed booking). `calendar-ops-poison` logs
  `CALENDAR_CLEANUP_FAILED`: delete the leftover event (`[NX]` / `[NX HOLD]`)
  in Outlook by hand.
* Inbound replies: the provider message id is checked first and claimed last,
  so a handler that crashed half way is retried instead of dropped.
* Timeouts: `TECHNICIAN_REPLY_TIMEOUT_MINUTES` (30), `MAX_TECHNICIAN_ATTEMPTS`
  (3), `BOOKING_HOLD_HOURS` (12), `EMERGENCY_REPLY_TIMEOUT_MINUTES` (5),
  `EMERGENCY_FANOUT` (2), `EMERGENCY_HOLD_MINUTES` (60), `CONFIRM_LEASE_SECONDS`
  (120), `MAX_CLARIFICATIONS` (2).
* Confirmation race: the `confirming` state with a lease, a deterministic Graph
  `transactionId`, and a post-write conflict check. See
  [ADR 0009](adr/0009-confirm-bookings-with-a-lease-and-idempotent-calendar-writes.md)
  and `backend/tests/test_booking_race.py`.

## Repository layout

```
backend/                     Function App: function_app.py (triggers), receptionist/ (workflow, store, graph, sms, matching, replies, seed), tests/
agent/                       agent instructions (instructions.md) and the published version (agent-version.json)
scripts/                     authorize_outlook.py (one-time owner authorization), create_connection.py, foundry_ops.py, twilio_ops.py, deployconf.py; hooks/ (azd postprovision, postdeploy)
scripts/e2e/                 live checks against Azure: agent_smoke.py, mcp_workflow.py, conversation.py, twilio_hybrid.py
chat-api/                    web chat backend (FastAPI container): sessions, rate limits, streaming
web/INTEGRATION.md           website integration contract; web/test_client/ standalone mobile test page
infra/                       azd Bicep: main.bicep, app/*.bicep (Function App, Key Vault, Foundry, RBAC, network), monitoring.bicep (alerts), env/*.env (dev/prod settings)
.github/workflows/           ci.yml, security.yml, deploy.yml (+ azd-environment.yml, called per environment)
```

## Local development

Python 3.13 and [uv](https://docs.astral.sh/uv/) are the only prerequisites; uv
reads `.python-version` and `uv.lock`, so every machine gets the same versions.

```bash
uv sync                                   # .venv with runtime, dev and ops dependencies
uv run pre-commit install                 # ruff, mypy, uv-lock/export on every commit
uv run pytest                             # unit tests only, no Azure access
uv run ruff check . && uv run ruff format --check .
uv run mypy
```

Add a dependency with `uv add <package>` (runtime) or `uv add --group dev <package>`;
the pre-commit hook regenerates `backend/requirements.txt` from `uv.lock`.

To run the whole backend locally against the real agent, Outlook and WhatsApp, see [LOCAL_LIVE.md](LOCAL_LIVE.md).

`local.settings.json` is git-ignored. To run tools locally against the real
token cache (needs `az login` and Storage Blob Data Owner on the storage
account, which `infra/app/rbac.bicep` grants to the deployer):

```powershell
$env:GRAPH_CLIENT_ID="<graph-client-id>"
$env:AzureWebJobsStorage__blobServiceUri="https://<storage-account>.blob.core.windows.net/"
uv run --directory backend python -c "import function_app as f; print(f.status._function.get_user_function()(None).get_body().decode())"
```

## Azure deployment

`azd up` builds a whole environment from the repository: Bicep (Function App, storage,
Key Vault, monitoring and alerts, Foundry account, project and model, and the chat API's
registry, Container Apps environment and app), the code of both services, and two
hooks in `azure.yaml`:

| Hook | Script | Does |
|------|--------|------|
| postprovision | `scripts/hooks/postprovision.py` | creates a random `sms-webhook-secret` in Key Vault if none exists (never overwrites, never prints) |
| postdeploy | `scripts/hooks/postdeploy.py` | reads the `mcp_extension` key from ARM, writes the Foundry connection `receptionist-mcp`, publishes a new agent version from `agent/instructions.md` |

```bash
# from the repository root (azure.yaml is there)
azd env new ai-receptionist-dev            # once per environment
azd env set AZURE_ENV_TYPE dev             # or copy the values from infra/env/dev.env
azd env set ALERT_EMAIL <owner email>      # optional; no alerts without it
azd up                                     # provision + deploy + hooks
azd deploy                                 # later: code only (also republishes the agent)
azd provision --preview                    # what-if before applying infra changes
```

`infra/env/dev.env` and `infra/env/prod.env` are the reviewed, non-secret settings for
each environment; the deploy workflow loads them, and you can `azd env set` the same
values locally. `AZURE_ENV_TYPE` (dev or prod) drives log retention, Key Vault purge
protection, maximum instances, alert severity, and whether the deployer gets direct
data access (dev only).

### Region

New environments (`infra/env/dev.env`, `prod.env`) run in **Sweden Central**, Foundry
included. The operator is in Italy, so the data and the operations stay in the EU, and
Sweden Central is the EU region with the widest catalogue for what this template uses:
Flex Consumption, Container Apps, Azure Managed Redis and the Foundry model deployments.
Italy North (Milan) is closer, but it is a newer region with a smaller catalogue; it can be
used once every service above is offered there. A few milliseconds of extra latency do not
matter for a chat whose turns take seconds.

Changing `AZURE_LOCATION` does not move an existing environment: the resource group and
most resources are pinned to their region. Moving means a new azd environment and the
data copied across (tables, Key Vault secrets, the Outlook authorization).

`azd provision --preview` (and the deploy workflow's what-if step) fails before any change
if a resource type or model is not offered in the chosen region, which is how a region change
is checked. The model deployment uses the `GlobalStandard` SKU, which may process prompts in
any region; for EU-only processing switch the deployment SKU to `DataZoneStandard`.

### Deployment profiles

The same template deploys three kinds of environment; `AZURE_ENV_TYPE` picks one.

| | demo (default) | dev | prod |
| --- | --- | --- | --- |
| Purpose | one public, live portfolio environment | test before prod | a business serving customers |
| Chat API replicas | 0 to 1 (scale to zero) | 0 to 1 | 1 to 5 (one always warm) |
| Redis | sidecar in the chat app | sidecar | Azure Managed Redis, Entra sign-in |
| Model quota | 10k tokens/min | 50k | 50k |
| Agent turns per day | 100 (`CHAT_DAILY_TURN_LIMIT`) | unlimited | unlimited |
| Log ingestion cap | 1 GB/day | none | none |
| Budget alert | 10/month | 25/month | 150/month |
| Texts | mock, or real only to `SMS_REAL_ALLOWLIST` | mock | real provider |

`deploy.yml` deploys `demo` unless the repository variable `AZURE_DEPLOY_MODE` is `dev-prod`.
Moving from the demo to a business setup is a settings change, not a rewrite: switch the mode,
create the `dev` and `prod` GitHub environments, and the same Bicep produces the larger shape.

**What caps spend in the demo.** An Azure budget only sends alerts; Azure has no hard spending
cap on pay-as-you-go subscriptions (only free-credit subscriptions such as the Free Trial or
Visual Studio credits stop at their limit). So the template bounds every cost that scales with
traffic: the chat app cannot exceed one replica, the model quota limits tokens per minute,
the chat API refuses agent turns after the daily cap (status `daily_limit`), per-visitor rate
limits still apply, and Log Analytics stops ingesting at its daily cap. The budget then alerts
if anything else drifts.

### Chat API in Azure

The deploy workflow builds `chat-api/Dockerfile`, publishes it to GitHub Container Registry as a
public image (`ghcr.io/<owner>/<repo>-chat-api`, free), and passes its digest to Bicep
(`CHAT_IMAGE`), so a deploy runs exactly the image CI built and no Azure container registry is
needed. A local `azd up` without `CHAT_IMAGE` runs a public placeholder; set it to a published
digest to run the real app. The first time the image is published, check that the package is
public (GitHub → Packages → the package → Package settings → visibility).

Set the website origin before a cross-origin widget is used:
`azd env set CHAT_ALLOWED_ORIGINS https://www.example.com`, then `azd provision`. The public
URL is `azd env get-value SERVICE_CHAT_URL`.

### Texts in the demo

`SMS_REAL_ALLOWLIST` (comma-separated E.164 numbers, a GitHub secret because a phone number is
personal data) turns on demo texting: with a real provider (`SMS_PROVIDER=twilio`), only those
numbers get real texts; every other text is recorded by the mock provider instead, and replies
can be simulated through the signed mock webhook. Put your own phone on the list to receive the
technician's text live during a demo; a visitor's number is never texted. A Twilio trial account
also only texts verified numbers, which is a second guard.

### Existing environment `nexroza-calendar-mcp`

That environment's Foundry project lives in another resource group and region. Before
the next `azd provision` there:

```bash
azd env set FOUNDRY_ENABLED false     # keep the existing Foundry project; the hook skips
azd env set AZURE_ENV_TYPE prod       # it serves the live demo
azd env set ALERT_EMAIL <owner email> # alerts now deploy with the app
azd env set EXISTING_FOUNDRY_PROJECT_ENDPOINT <project endpoint>   # the chat API calls this project
```

Because Foundry is outside the template there, grant the chat API identity access to it once,
after the first provision (`CHAT_IDENTITY_PRINCIPAL_ID` is an azd output):

```bash
az role assignment create --role "Azure AI User" \
  --assignee-object-id "$(azd env get-value CHAT_IDENTITY_PRINCIPAL_ID)" --assignee-principal-type ServicePrincipal \
  --scope <resource id of the existing Foundry account>
```

As a prod environment it also gets Azure Managed Redis (see the cost section).

`SMS_WEBHOOK_SECRET` is already in that azd environment; provisioning writes it to Key
Vault once and the app setting becomes a Key Vault reference. Afterwards delete the four
alert rules and the action group `ag-nexroza-calendar` that the old manual monitoring
command created, because the module now creates its own, named after the environment.

If you deployed before the repository moved `azure.yaml` to the root, move
your local `src/FunctionsMcpTool/.azure/` folder to `.azure/` at the root so
azd finds the existing environment.

## Continuous deployment (GitHub Actions)

`.github/workflows/deploy.yml`: push to `main` → CI → **dev** → approval → **prod**,
with OIDC (no Azure secret in GitHub). It does nothing until the one-time setup below is
done and the repository variable `AZURE_DEPLOY_ENABLED` is `true`. See ADR 0006.

One-time setup, per environment (`demo`; or `dev`, then `prod` with `AZURE_DEPLOY_MODE=dev-prod`):

1. **Identity.** Create an Entra app registration (for example `gh-ai-receptionist-dev`)
   and add a federated credential: issuer `https://token.actions.githubusercontent.com`,
   subject `repo:amir-khosravi/AI-Receptionist:environment:dev`, audience
   `api://AzureADTokenExchange`.
2. **Azure roles.** Give its service principal *Owner* on the target subscription (or
   *Contributor* plus *Role Based Access Control Administrator*): the templates create the
   resource group and role assignments.
3. **Graph permission.** `infra/app/entra.bicep` creates an app registration, so grant the
   application permission `Application.ReadWrite.OwnedBy` on Microsoft Graph, with admin
   consent.
4. **GitHub environment.** Settings → Environments → `demo` (or `dev` / `prod`). Variables
   `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID`, optionally
   `GRAPH_CLIENT_ID`, `SMS_PROVIDER`, `TWILIO_ACCOUNT_SID`, `TWILIO_FROM_NUMBER`; secrets
   `ALERT_EMAIL` and `SMS_REAL_ALLOWLIST` (both optional). On **prod**, add yourself under
   *Required reviewers* and limit deployment branches to `main`.
5. Set the repository variable `AZURE_DEPLOY_ENABLED=true`.

Provider secrets never go into GitHub. After the first prod deployment, set them in Key
Vault (`az keyvault secret set --vault-name <vault> --name twilio-auth-token --value ...`);
the Function App picks them up through Key Vault references.

## One-time Outlook owner authorization

```powershell
uv run scripts/authorize_outlook.py
```

1. A **private** Edge/Chrome window opens with a forced fresh login. Sign in
   with the Microsoft account whose Outlook holds the technician calendars and
   accept the Calendar consent.
2. The script verifies `/me` and `/me/calendars`, warns about missing
   calendars, uploads the MSAL cache to `mcp-auth/msal-token-cache.json` with
   your `az login` identity, and forces a silent refresh to prove the Function
   App can renew tokens on its own.

Why a private window: a stale "Signed in" Microsoft-account session in the
normal browser profile makes `login.microsoftonline.com/consumers` return an
opaque `server_error` (and the device-code page "temporary problem",
errcode 10868). That was the root cause of the original failures.

## Outlook reauthorization procedure

Symptoms: alert *Nexroza: Outlook authorization or Graph failure*, or
`GET /api/status` → `503 {"error":"reauthorization_required"|"not_authorized"}`,
or the chatbot says live availability cannot be checked. Causes: password
change, revoked consent, ~90 days without use (personal accounts), account
security event.

1. Run `tools\authorize_outlook.py` again (same steps as above). Nothing else
   changes; no redeploy.
2. Confirm: `tools\authorize_outlook.py --verify-only` and `GET /api/status`
   → `200 {"outlook_connected": true, "missing_calendars": []}`.

## Microsoft Foundry MCP connection

Everything is in the existing project — no duplicate resources.

| Item | Value |
|------|-------|
| Project endpoint | `https://<foundry-account>.services.ai.azure.com/api/projects/<foundry-project>` |
| Agent | `Plumbing-Service-Coordinator` (latest version carries the instructions in `agent/instructions.md` and the MCP tool) |
| Project connection | `nexroza-calendar-mcp` — category `RemoteTool`, auth `CustomKeys`, stores the header `x-functions-key` = Function `mcp_extension` system key |
| MCP tool | `server_label: nexroza_calendar`, `project_connection_id: nexroza-calendar-mcp`, `require_approval: never`, `allowed_tools: [list_technician_calendars, get_technician_work_status]` |

Environments built by azd do both steps below in the postdeploy hook. For a Foundry
project managed outside azd (`FOUNDRY_ENABLED=false`), re-create / update by hand:

```powershell
# (re)create the connection / rotate the key — reads the key from Azure, never prints it:
uv run scripts/create_connection.py
# publish a new agent version from the tracked definition:
az rest --method post --resource https://ai.azure.com `
  --url "https://<foundry-account>.services.ai.azure.com/api/projects/<foundry-project>/agents/Plumbing-Service-Coordinator/versions?api-version=2025-11-15-preview" `
  --headers "Content-Type=application/json" --body @agent/agent-version.json
```

`agent/agent-version.json` is generated from `agent/instructions.md`
(no secrets; the key lives only in the project connection).

### Website integration (for the web developer)

Full contract: [web/INTEGRATION.md](web/INTEGRATION.md). Runnable reference: the chat API in [chat-api/](../chat-api/README.md) (`docker compose up --build` for the scripted agent, or uvicorn on the host for the real one) serves `/api/v1/chat` and `/api/v1/chat/stream` with server-issued sessions, validation, Redis rate limits and a honeypot, and the mobile test page in `web/test_client/` (consent notice, loading and error states, tracking-reference shortcut).

The website **backend** (never the browser) calls the Foundry Responses API
with the agent reference. Minimal Python (`azure-ai-projects>=2.0.0` and `openai`):

```python
from azure.ai.projects import AIProjectClient
from azure.identity import DefaultAzureCredential

# DefaultAzureCredential: managed identity or a service principal with "Azure AI User" on the project

project = AIProjectClient(
    endpoint="https://<foundry-account>.services.ai.azure.com/api/projects/<foundry-project>",
    credential=DefaultAzureCredential(),
)
client = project.get_openai_client()
resp = client.responses.create(
    input=[{"role": "user", "content": f"Current Toronto date: {today_yyyy_mm_dd}\n\n{customer_message}"}],
    previous_response_id=previous_id_or_None,  # keep the conversation
    extra_body={"agent_reference": {"name": "Plumbing-Service-Coordinator", "type": "agent_reference"}},
)
answer = resp.output_text
```

Requirements for the site:
* Prepend `Current Toronto date: YYYY-MM-DD` (America/Toronto) to each turn so
  "tomorrow"/"next Monday" resolve correctly; the agent asks for an exact date
  if it is missing.
* Authenticate the backend to Foundry with an Entra identity that has the
  **Azure AI User** role on the project. Do not put Foundry or Function keys in
  browser code.
* Customers are never asked to sign in; the MCP key never leaves Foundry.
* `scripts/e2e/agent_smoke.py` is a ready-made regression test of the whole path.

## Required settings and secret-handling rules

| Where | Name | Purpose | Secret? |
|-------|------|---------|---------|
| Function App setting | `GRAPH_CLIENT_ID` | Entra client id | no |
| Function App setting | `GRAPH_AUTHORITY` (optional) | default `https://login.microsoftonline.com/common` | no |
| Function App setting | `SMS_PROVIDER` | `mock` / `twilio` / `acs` | no |
| Key Vault secret `sms-webhook-secret` → app setting `SMS_WEBHOOK_SECRET` (Key Vault reference) | HMAC / Event Grid key for `/api/sms/inbound` | **yes** (random, created by the postprovision hook; rotate with `az keyvault secret set`) |
| Key Vault secret `twilio-auth-token` → `TWILIO_AUTH_TOKEN` (Key Vault reference); app settings `TWILIO_ACCOUNT_SID`, `TWILIO_FROM_NUMBER` (azd: `TWILIO_*`) or `ACS_ENDPOINT`, `ACS_FROM_NUMBER` | real provider (when approved) | token **yes**; SID and number no |
| Function App setting | `SMS_TEST_RECIPIENT_OVERRIDE` | one-off live-test recipient; remove after the test | yes (phone) |
| Function App setting | `TWILIO_TRIAL_TEMPLATE` | trial-account template mode for connectivity tests only; remove after the test | no |
| Function App setting | `PUBLIC_BASE_URL` | public https base used to validate provider webhook signatures | no |
| Function App settings | `TECHNICIAN_REPLY_TIMEOUT_MINUTES`, `MAX_TECHNICIAN_ATTEMPTS`, `BOOKING_HOLD_HOURS`, `EMERGENCY_REPLY_TIMEOUT_MINUTES`, `EMERGENCY_FANOUT`, `EMERGENCY_HOLD_MINUTES`, `CONFIRM_LEASE_SECONDS`, `MAX_CLARIFICATIONS` | workflow tuning | no |
| Function App setting | `OWNER_ALERT_PHONE` | owner mobile for emergency SMS alerts (empty = off) | yes (phone) |
| Function App setting | `BRAND_NAME` | business name in customer SMS | no |
| Function App setting | `AzureWebJobsStorage__tableServiceUri` | table endpoint (managed identity) | no |
| Function App settings | `AzureWebJobsStorage__*`, `APPLICATIONINSIGHTS_*`, `WEBSITE_AUTH_*`, `OVERRIDE_USE_MI_FIC_ASSERTION_CLIENTID` | platform / managed identity — do not edit | no |
| Function App | `mcp_extension` system key | authenticates MCP callers | **yes** — lives in Function keys and the Foundry connection only |
| Function App | `default` function key | `/api/status` health endpoint | yes |
| Blob `mcp-auth/msal-token-cache.json` | Outlook refresh token | delegated Graph access | **yes** — private container, managed identity, never downloaded into the repo |

Rules: provider secrets live only in Key Vault and reach the app through Key Vault
references resolved with its managed identity (ADR 0007); an unresolved reference is
treated as a missing secret, never used as a value. No client secret exists or is needed (public client + PKCE); keys are
read with `az functionapp keys list` into variables, never typed or printed;
`.gitignore` blocks `local.settings.json`, `msal-token-cache*.json`, `.env*`;
`detect-secrets`/pattern scans run before commits.

## MCP authentication

* Endpoint requires the `mcp_extension` **system key** in `x-functions-key`
  (or `?code=`); missing/wrong key → `401`. `host.json` has no anonymous
  override.
* App Service Authentication stays enabled with `AllowAnonymous` so keys, not
  Entra sign-in, gate the endpoint (`infra/app/api.bicep`).
* Rotate: `az functionapp keys set -g rg-nexroza-calendar-mcp -n <function-app> --key-type systemKeys --key-name mcp_extension --key-value <new>` then update the Foundry connection `nexroza-calendar-mcp`.

## Testing

| Layer | Command | Expect |
|-------|---------|--------|
| Unit | `uv run pytest` (repository root) | all pass, no Azure access: validation, transitions, matching/area/schedule, OFF/SICK/VACATION exclusion, ON_CALL fallback, DST, duplicate webhooks, decline, timeout, fallback, confirmation, Graph failure, concurrency, secure lookup, injection, SMS failure, provider signatures |
| Storage contract | start Azurite, then `AZURITE_CONNECTION_STRING=UseDevelopmentStorage=true uv run pytest -m integration` | `MemoryStore` and `TableStore` pass the same assertions (CI runs this with an Azurite service container) |
| Twilio hybrid live test | `uv run scripts/e2e/twilio_hybrid.py [--resume]` | one real outbound SMS + Twilio-signed delivery callback; simulated carrier step with a correctly signed inbound webhook; 403 on missing/invalid signature; duplicate ignored; MCP + agent read the proposal |
| Deployed workflow | `uv run scripts/e2e/mcp_workflow.py` | create → match → send → queue → signed webhook (403 on bad signature, duplicate ignored) → status → confirm → Outlook event → cleanup |
| Poison queue | enqueue a malformed message on `sms-outbound` | `POISON_MESSAGE` trace and `poison_sms_outbound` invocation |
| Web client | `docker compose up --build` (scripted agent) or uvicorn on the host (real agent) | `/api/v1/chat` 200 / 400 / 409 / 429 / 503 behaviour |
| Function health | `curl -H "x-functions-key: $FKEY" https://<function-app>.azurewebsites.net/api/status` | `200 … "outlook_connected": true` |
| MCP auth | POST `/runtime/webhooks/mcp` without key | `401` |
| MCP tools | POST `tools/list`, `tools/call` with `x-functions-key` | both tools; JSON statuses |
| Stored authorization | `tools\authorize_outlook.py --verify-only` | silent refresh OK, 3 calendars found |
| Foundry availability | `uv run scripts/e2e/agent_smoke.py` (or with a quoted question) | tool call logged for every availability answer |
| Foundry full conversation | `uv run scripts/e2e/conversation.py` | safety check → details → reference → technician reply (webhook) → status → confirm → `confirmed` |

## Monitoring

`infra/monitoring.bicep` is a module of `main.bicep`, so every environment gets the same
alerts. It deploys when `ALERT_EMAIL` is set. Rule names start with the environment name;
in dev every severity is lowered by two so test noise does not page anyone.

| Alert | Signal | Severity (prod) |
|-------|--------|-----------------|
| Outlook authorization or Graph failure | `OUTLOOK_HEARTBEAT_FAILED`, silent refresh failures, Graph errors | 1 |
| MCP server errors | tool exceptions, blob cache access failures, `OUTLOOK_HEARTBEAT_DEGRADED` (missing calendar), worker crashes | 2 |
| Function App HTTP 5xx | `requests` with 5xx | 2 |
| Service-request workflow failures | `SERVICE_REQUEST_FAILED`, `SMS_SEND_FAILED` / `SMS_DELIVERY_FAILURE`, `SMS_WEBHOOK_SIGNATURE_INVALID`, `POISON_MESSAGE`, `REQUEST_EXPIRED`, `TECHNICIAN_TIMED_OUT`, `BOOKING_FAILED`, `BOOKING_CONFLICT_AFTER_CREATE`, `CALENDAR_CLEANUP_FAILED` | 2 |

The Function's `outlook_heartbeat` timer (every 30 min) checks Graph even with
no traffic. Emails go to the action group `ag-<environment>`; alerts carry markers and redacted ids only, never customer data. Cost ≈ US$2/month per environment.

## Troubleshooting

| Symptom | Likely cause | Fix |
|---------|--------------|-----|
| `server_error` during owner sign-in, no description | stale Microsoft-account browser session | the script already uses a private window; make sure you typed the password (fresh login) |
| `/api/status` → 503 `not_authorized` | token cache missing | run `scripts/authorize_outlook.py` |
| `/api/status` → 503 `reauthorization_required` | refresh token revoked/expired | run `scripts/authorize_outlook.py` |
| `CALENDAR_NOT_FOUND` / `missing_calendars` | calendar renamed/deleted in Outlook | recreate with the exact name |
| MCP `401` from Foundry | key rotated | update connection `nexroza-calendar-mcp` |
| Agent answers without a tool call | instructions changed | re-publish from `agent/agent-version.json`; run `scripts/e2e/agent_smoke.py` |
| `TypeError … correlation_id` in logs | `msal.acquire_token_silent` does not accept that kwarg | keep the call as in `function_app.py` |
| Logs: App Insights via Log Analytics `log-<token>` | | `AppTraces | where Message has "correlation_id=<id>"` |

## Cost (approximate, monthly)

Prices change and differ by region; these are estimates as of December 2026, not quotes.

**Demo environment (the default).** Expected US$1–3 a month at portfolio traffic.

| Item | Why it is cheap | Estimate |
| --- | --- | --- |
| Chat API (Container Apps, Consumption) | scales to zero; the monthly free grant (180,000 vCPU-seconds, 360,000 GiB-seconds, 2 million requests) covers demo use | US$0 |
| Functions (Flex Consumption) | pay per execution with a free grant; the one-minute sweep timer stays small | US$0–1 |
| Foundry `gpt-5-mini` | pay per token, a cent or two per conversation; at most 100 turns a day | US$0–2 typical; worst case about US$7 if the daily cap is hit every day |
| Storage, Key Vault | tiny volume | < US$1 |
| Log Analytics, Application Insights | under the 5 GB/month free allowance; capped at 1 GB/day | US$0 |
| Container image | public on ghcr.io | US$0 |
| Managed identities, Entra app, budget | no charge | US$0 |
| Alert rules (only if `ALERT_EMAIL` is set) | log alert rules bill per rule | about US$2–5 |
| Real texts (optional) | Twilio trial credit, or a number at about US$1/month plus about US$0.01 per text | US$0–2 |

**Business setup (dev + prod).** Each environment pays the items above. Prod also keeps one chat
replica warm (0.5 vCPU, 1 GiB at the idle rate) and runs Azure Managed Redis `Balanced_B0`, which
is its largest fixed cost; check the current
[Container Apps](https://azure.microsoft.com/pricing/details/container-apps/) and
[Managed Redis](https://azure.microsoft.com/pricing/details/managed-redis/) prices before the
first prod deploy. Real SMS: Twilio Canadian local number about US$1.15/month plus about
US$0.0083 a segment; ACS toll-free about US$2/month plus about US$0.0075 a message.
