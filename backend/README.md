# backend — Azure Functions MCP server

The Azure Function App (name in `deploy.env` → `NEXROZA_FUNCTION_APP`).
Architecture, owner authorization, Foundry connection, monitoring and
troubleshooting are in the [repository README](../README.md) and
[docs/OPERATIONS.md](../docs/OPERATIONS.md).

```bash
uv sync                 # from the repository root
uv run pytest           # unit tests (backend/tests)
azd deploy api          # deploy this app (azure.yaml is at the repository root)
```

Files: `function_app.py` (MCP tools, `/api/status`, `outlook_heartbeat` timer),
`receptionist/` (domain: workflow, store, graph, sms, matching, replies),
`host.json` (MCP endpoint requires the `mcp_extension` system key), `tests/`.

`requirements.txt` is generated from `uv.lock` by a pre-commit hook so the
Functions remote build installs exactly the locked versions. Do not edit it by
hand; change `pyproject.toml` and run `uv lock`.

`local.settings.json` is git-ignored; create it locally with
`FUNCTIONS_WORKER_RUNTIME=python` and `AzureWebJobsStorage=UseDevelopmentStorage=true`
if you run `func start`.
