# 0014. Deploy one low-cost public demo environment by default; keep dev and prod as the path to scale

- Status: Accepted
- Date: 2026-12-17

## Context

The project runs live as a public portfolio deployment: anyone with the link can use it,
traffic is light and irregular, and there is no business paying for it. The dev/prod design
in ADR 0006 and ADR 0013 assumes a business: two environments, a warm replica, managed
Redis, and a container registry. Those carry fixed monthly costs that a demo does not need.
A public link also invites abuse, and the costs that grow with traffic (model tokens, logs,
compute) must stay bounded without anyone watching. Azure has no hard spending cap on
pay-as-you-go subscriptions: budgets only send alerts.

## Decision

- A third environment type, `demo`, deployed by default (`AZURE_DEPLOY_MODE` selects
  `dev-prod` instead). It is a real, public deployment of the same template: Functions on Flex
  Consumption, the chat API on Container Apps, Foundry, Key Vault, monitoring.
- **No fixed-cost resources.** The chat app scales to zero and to at most one replica, with Redis
  as a sidecar. The image is published by the deploy workflow to GitHub Container Registry as a
  public image (free) and passed to Bicep by digest. This replaces the Azure Container Registry
  of ADR 0013 in every environment, and `chat` is no longer an azd service.
- **Spend is bounded in the template, not by the budget.** Every traffic-driven cost has a ceiling:
  at most one replica, a 10k tokens/minute model quota, a daily cap on agent turns across all visitors
  (`CHAT_DAILY_TURN_LIMIT`, enforced in Redis before the agent is called; status `daily_limit`),
  the existing per-session and per-client limits, and a 1 GB/day Log Analytics ingestion cap.
- **A budget with alerts** on the resource group (`BUDGET_MONTHLY_AMOUNT`): email at 50% and 90%
  of actual spend and at 100% of forecast, to subscription Owners and Contributors and
  `ALERT_EMAIL`. It reports drift; it does not stop anything.
- **Texts in the demo.** `SMS_REAL_ALLOWLIST` makes a real provider text only the listed numbers (the
  operator's own phone); every other text is recorded by the mock provider. Visitors' numbers are
  never texted. The list is personal data, so it comes from a GitHub secret, not the env files.

## Alternatives considered

- Run the dev/prod pair for the portfolio — two environments and prod's fixed costs for traffic
  that one scale-to-zero environment handles.
- Keep Azure Container Registry — about US$5 a month per environment for an image that is
  public anyway; GHCR is free for public images and CI already holds the credential it needs.
- A budget action that stops resources at the limit — needs an automation account or Logic App
  with rights to change the deployment; the per-cost ceilings make it unnecessary for a demo.
- A free-credit subscription as the hard cap — valid and recommended where available, but it
  is a subscription choice outside the template.
- Mock texts only — safest, but the demo is more convincing when the operator's phone receives
  the technician's text live; the allowlist keeps that without risking visitors' numbers.

## Consequences

- Expected cost is a few US dollars a month; the worst case is bounded by the daily turn cap
  (estimates in `docs/OPERATIONS.md`).
- After 100 agent turns in a UTC day the demo answers with a polite limit message until midnight UTC.
- The first visit after an idle period waits for a cold start of the chat container.
- Moving to a business setup is a variable change (`AZURE_DEPLOY_MODE=dev-prod`) plus the GitHub
  environments, not a redesign.
- The public image on ghcr.io must stay public (checked once after the first publish).
