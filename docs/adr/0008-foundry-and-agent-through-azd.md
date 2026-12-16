# 0008. Foundry in Bicep, agent published by an azd hook

- Status: Accepted
- Date: 2026-12-16

## Context

The Foundry account, project, model deployment, MCP connection and agent were created by
hand, in a different resource group and region from the Function App, with a Python
script for the connection and a hand-written `az rest` call for the agent. A new
environment could not be built from the repository.

## Decision

- `infra/app/foundry.bicep` declares the Foundry (AI Services) account with local auth
  disabled, one project, and the model deployment, in its own region parameter because
  model availability differs by region. The deployer gets *Azure AI User* on it.
- Two things cannot be in Bicep, so azd hooks in `azure.yaml` do them:
  - the **MCP connection** stores the Function App's `mcp_extension` system key, which only
    exists once the code is deployed and the host has started;
  - the **agent version** is a data-plane object, not an ARM resource.
  `scripts/hooks/postdeploy.py` reads the key from ARM (never printed), writes the
  connection, and publishes a new agent version built from `agent/instructions.md` (the
  single source of the prompt) and the tool list in `agent/agent-version.json`. The commit
  SHA goes into the version's metadata, so each agent version traces to a commit.
- `FOUNDRY_ENABLED=false` keeps an environment on a Foundry project managed elsewhere; the
  hook then skips.

## Alternatives considered

- Keep the manual steps in the runbook — works, but a new environment takes an afternoon
  and the steps drift from what is actually deployed.
- Create the connection in Bicep with `listKeys()` — fails on the first deployment, because
  the system key does not exist until the MCP extension has started.
- Entra ID between Foundry and the Function App instead of the key — the better end state,
  tracked in the security hardening work; it removes the connection secret entirely.

## Consequences

- `azd up` builds the whole system: infrastructure, code, connection and agent.
- Every deploy publishes a new, immutable agent version; rolling back is pointing the
  website at the previous version.
- The model and its capacity are settings in `infra/env/*.env`, reviewed like code.

## Interview question this answers

"How do you deploy the AI part?" — The same way as the rest: the Foundry account, project
and model are Bicep, and an azd hook publishes the agent from the prompt file in the repo
after the backend is live. Things that only exist after deployment, like the function key
in the connection, are done in that hook, not forced into the template.
