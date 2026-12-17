# 0013. Host the chat API on Container Apps, with managed Redis in prod and a sidecar in dev

- Status: Accepted; the container registry part is superseded by [0014](0014-low-cost-public-demo-environment.md)
- Date: 2026-12-17

## Context

ADR 0012 made the chat API a stateless container that keeps its state in Redis. It now
needs a home in each azd environment, provisioned by the same `azd up` as the rest of the
system, with no registry password, no Redis access key and no agent key anywhere. The two
environments have different needs: dev is for test conversations and should cost close to
nothing when idle; prod serves customers and should neither cold-start nor lose sessions.

## Decision

- **Azure Container Apps** (Consumption workload profile) runs the image. Ingress is external
  HTTPS only, target port 8000, one revision at a time. Prod keeps one replica warm and scales
  to five on concurrent requests; dev scales to zero.
- **Azure Container Registry (Basic)** per environment, admin user and anonymous pull off. The
  app pulls with its user-assigned identity (AcrPull). `azd deploy` builds the image in the
  registry (`remoteBuild`), so neither CI nor a developer needs Docker to deploy.
- **One user-assigned identity** for the chat API, created before everything that grants it
  access: AcrPull on the registry, Azure AI User on the Foundry account, and the data access
  policy on Redis. `AZURE_CLIENT_ID` selects it for `DefaultAzureCredential`.
- **Prod Redis: Azure Managed Redis `Balanced_B0`**, TLS on port 10000, Entra sign-in only
  (access keys disabled). The app authenticates with a token for `https://redis.azure.com`,
  cached and refreshed five minutes before expiry; the identity's object id is the user name.
  Azure Managed Redis is the successor of Azure Cache for Redis, whose tiers are being retired.
- **Dev Redis: a sidecar container** in the same app, bound to localhost, no persistence, with
  the app capped at one replica so every request sees the same state.
- **Client address for rate limits**: the ingress appends the caller's address to
  `X-Forwarded-For`. The app trusts exactly one hop from the right (`CHAT_TRUSTED_PROXY_HOPS=1`);
  entries further left are client-written and would let a caller dodge the per-client limit.
  uvicorn's own proxy-header handling is off so there is one rule, in tested code.
- **Logs** go to the existing Log Analytics workspace through a diagnostic setting
  (`azure-monitor` destination), so no workspace key is handed to the environment.
- **First provision**: there is no image yet, so a public placeholder runs with the real port,
  settings and sidecar but no probes. azd records the deployed image (`SERVICE_CHAT_IMAGE_NAME`)
  and later provisions keep it and add the liveness (`/healthz`) and readiness (`/readyz`) probes.
- The deploy workflow smoke-tests `/readyz` after each deploy, without sending a chat turn.

## Alternatives considered

- Azure Managed Redis in dev too — same topology everywhere, but a fixed monthly cost for an
  environment that is idle most of the time. Dev sessions are disposable, so a sidecar is enough.
- Redis as its own container app — needs TCP ingress, which needs a VNet-integrated
  environment; more moving parts than a sidecar for no benefit at one replica.
- Azure Cache for Redis — on its retirement path; new work goes to Azure Managed Redis.
- Access keys in Key Vault instead of Entra sign-in — works, but a key is still a secret to rotate;
  Entra removes it entirely, like the storage account and Foundry already do.
- App Service for containers — always-on plan cost in dev, no scale to zero, and no sidecars on
  the Linux plans this template would use.
- uvicorn `--forwarded-allow-ips="*"` — trusts every hop, so the left-most, client-written address
  would be used. The ingress addresses are not fixed without a VNet, so a hop count is the safe rule.
- Building images in CI and pushing them — needs Docker and registry credentials in the workflow;
  the registry build uses the identity azd already has.

## Consequences

- One `azd up` creates the chat API with everything it needs, in dev and prod.
- Prod gets two new fixed monthly costs: the warm replica and Azure Managed Redis. Dev adds the
  registry and near-zero compute when idle. Figures are in `docs/OPERATIONS.md`.
- Dev conversations are lost whenever its single replica stops; that is accepted for test traffic.
- A Foundry project managed outside the template (`foundryEnabled=false`) needs the endpoint
  passed in and the Azure AI User role granted by hand once (documented in the runbook).
- Until the first deploy, and between the first deploy and the next provision, the app has no
  custom probes; the platform's default TCP probe applies.
- `CHAT_ALLOWED_ORIGINS` must be set to the client website before a cross-origin widget works.
