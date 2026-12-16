# 0002. Repository layout by deployable unit

- Status: Accepted
- Date: 2026-12-16

## Context

The repository started as a fork of Microsoft's `remote-mcp-functions-python`
sample. It still held three unrelated sample apps under `src/`, the sample's
media and GitHub files, and four product names. Live scripts that call Azure and
send real SMS were named `test_*.py`, so they looked like unit tests. A reviewer
spends about 30 seconds on the tree, and it read as a tutorial fork.

## Decision

One top-level folder per deployable unit or concern:

| Folder | Holds |
|---|---|
| `backend/` | Azure Functions app (`function_app.py`, `receptionist/` domain package, unit tests) |
| `agent/` | the Foundry agent definition: prompt and published version |
| `web/` | website-facing code and the integration contract |
| `infra/` | Bicep for azd; `azure.yaml` sits at the root and points at `./backend` |
| `scripts/` | operator tooling; `scripts/e2e/` holds live checks with non-test names |
| `docs/` | runbook and these ADRs |

The sample apps, `hello_tool_with_auth.py`, the sample media and the sample
`.github` files are deleted. The product is called AI Receptionist and the
package `receptionist`; Nexroza Plumbing is only the fictional demo client.

## Alternatives considered

- Keep `src/<App>/` — the generic sample naming says nothing about the product
  and invites more sample apps.
- A monorepo tool (Nx, Pants) — far more than a three-part project needs.
- Live checks under `tests/e2e/` behind a pytest marker — works, but one
  forgotten `-m` flag sends a real SMS. Scripts that are not named `test_*` and
  sit outside `testpaths` cannot be collected by accident.

## Consequences

- `pytest` from the root runs only fast, offline unit tests.
- azd runs from the root; an existing local `.azure/` environment folder must
  move from `src/FunctionsMcpTool/.azure/` to the root.
- Deployed Azure names (Foundry connection, alert rules, `NEXROZA_*` deploy
  settings) keep their old names until the infrastructure work renames them
  together with the resources.

## Interview question this answers

"Walk me through the repo." — Each top-level folder is one thing you deploy or
operate: the Functions backend, the agent definition, the web surface and the
infrastructure, plus scripts and docs. Anything that touches real Azure is a
script you run on purpose, never a test that runs by accident.
