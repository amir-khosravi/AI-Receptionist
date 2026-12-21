# 0016. Message technicians over WhatsApp, and run the backend locally against the real services

- Status: Accepted
- Date: 2026-12-21

## Context

Before the public deployment, one booking has to work end to end with nothing simulated: the hosted
Foundry agent, a real Outlook calendar, and messages to and from a real phone. The operator is in
Italy and wants the cost close to zero. Two things were missing.

**A two-way message channel that works in Italy.** Twilio's trial sends only its own preset texts. A paid
account can send any text, but an Italian recipient can only answer a domestic number, which Twilio
lists at US$45 a month with an identity check.

**A way for hosted services to reach a local backend.** The Foundry agent calls MCP tools from Azure,
and message replies arrive as webhooks, so both need a public HTTPS address.

## Decision

- A `whatsapp` provider behind the existing `SmsProvider` interface, using Meta's Cloud API. Its free test
  number can message up to five registered phones. Replies come to the same `/api/sms/inbound`
  webhook, checked with `X-Hub-Signature-256`, and go through the same queue and deterministic parser.
  `SMS_REAL_ALLOWLIST` applies unchanged.
- `compose.live.yaml` runs the Functions app in Microsoft's own container image, with the storage emulator
  and an ngrok tunnel on ngrok's fixed free domain. `scripts/live_local.py` drives the setup.
- The container host enforces function keys, unlike `func start`. The tunnel therefore exposes the same
  surface as Azure: the MCP endpoint needs the `mcp_extension` key and the webhook needs a valid signature.
- Local secrets are in `.env.live`: git-ignored, generated or typed without echo, never printed.
- Several technicians may share one phone. A reply is matched by its job code, or else to the
  newest open offer among them.

## Alternatives considered

- Twilio with an Italian number: real SMS, but a fixed monthly cost. The provider stays available.
- Twilio's WhatsApp sandbox: works, but needs an upgraded account with a paid balance.
- Azure Functions Core Tools: a lighter install, but it does not check keys, so a tunnel would publish the
  booking tools and the operator endpoints to anyone.
- Cloudflare quick tunnels: no account, but the address changes on every start and Server-Sent Events,
  which the MCP endpoint answers with, are not supported.

## Consequences

- Free-form WhatsApp text is only delivered within 24 hours of the recipient's last message. A business
  that contacts technicians at any time needs approved message templates, which are not implemented.
  A missed window shows up as a failed delivery (error 131047) on the stored message and in the logs.
- The backend answers only while the computer and the tunnel are on.
- Bicep has no WhatsApp settings yet; add them before a deployment uses this provider.
- CI starts the backend container, so a function the real host refuses to load fails the pull request.
