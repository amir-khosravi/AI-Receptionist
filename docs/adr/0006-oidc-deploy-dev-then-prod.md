# 0006. Deploy with OIDC through dev, then an approved prod

- Status: Accepted
- Date: 2026-12-16

## Context

Deployment was `azd deploy` from a laptop, into one environment that served as both test
and production, with monitoring deployed by a separate manual command. Nothing recorded
who deployed what, and a mistake went straight to the live system.

## Decision

- **deploy.yml** runs on every push to `main` (docs-only changes excepted): it calls
  `ci.yml`, then `azd-environment.yml` for **dev**, then for **prod**.
- **prod waits for a person.** The GitHub environment `prod` has required reviewers, so the
  job pauses until one approves. The rule lives in repository settings, not in the YAML, so
  a pull request cannot remove it.
- **No Azure secret in GitHub.** Each environment has its own Entra app registration with a
  federated credential for `repo:amir-khosravi/AI-Receptionist:environment:<name>`. The job
  asks GitHub for a short-lived OIDC token and exchanges it for an Azure token; nothing
  long-lived exists to leak or rotate. dev's identity cannot deploy prod.
- **Settings as reviewed files.** `infra/env/dev.env` and `infra/env/prod.env` hold the
  non-secret azd settings (region, environment type, SMS provider, model capacity). One
  `environmentType` parameter in Bicep derives the differences: log retention, Key Vault
  purge protection, maximum instances, alert severity, and whether the deployer may touch
  data directly (dev only). Each environment gets its own resource group.
- Each run shows `azd provision --preview` (what-if) before applying, deploys the code, and
  smoke-tests that the MCP endpoint exists and refuses a caller without a key.
- The workflow does nothing until the repository variable `AZURE_DEPLOY_ENABLED` is `true`,
  so merging it creates no cloud resources.

## Alternatives considered

- A service principal secret in GitHub secrets — works everywhere, but is a long-lived
  credential that must be rotated and can be exfiltrated by any compromised step.
- Deploy on tag or release only — fewer deployments, but dev drifts behind `main` and
  problems surface late. Continuous delivery to dev with a gate before prod is the usual
  middle ground.
- `.bicepparam` files per environment — typed and checked by the compiler, but azd reads
  `main.parameters.json`; env files fed into azd keep one path for laptops and CI.
- One environment with feature flags — cheaper, but a bad deploy then hits customers.

## Consequences

- Every production change is a reviewed commit, a green CI run, a successful dev deploy
  and a named approver, all in the Actions log.
- The one-time setup (two app registrations, federated credentials, role assignments,
  GitHub environments) is documented in `docs/OPERATIONS.md`, not automated.
- The deploying identity needs Owner (or Contributor plus Role Based Access Control
  Administrator) on its subscription, because the templates create role assignments, and
  the Graph permission `Application.ReadWrite.OwnedBy` for the Entra app in `entra.bicep`.
- An agent evaluation gate between dev and prod is still to come (with the eval suite).

## Interview question this answers

"How do you deploy?" — A merge to main runs CI, then deploys to dev with OIDC, so there is
no stored cloud secret. Prod is the same workflow with a different GitHub environment, and
it waits for a required reviewer. Infrastructure is Bicep, so prod is built from the same
templates as dev, with differences in one reviewed settings file.
