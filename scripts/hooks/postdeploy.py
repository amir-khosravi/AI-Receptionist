"""azd postdeploy hook: connect Foundry to the deployed MCP server and publish the agent.

Runs after `azd deploy` (and `azd up`), when the Function App code is live:
1. reads the Function App's mcp_extension system key from ARM (never printed),
2. creates or updates the Foundry project connection that holds it,
3. publishes a new agent version from agent/instructions.md and agent/agent-version.json.

Skips quietly when the environment has no Foundry project (FOUNDRY_ENABLED=false),
for example the original environment whose Foundry project lives elsewhere.
"""

from __future__ import annotations

import os
import sys

from azure.identity import DefaultAzureCredential

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import foundry_ops as ops

CONNECTION_NAME = "receptionist-mcp"
AGENT_NAME = os.environ.get("FOUNDRY_AGENT_NAME", "Plumbing-Service-Coordinator")


def env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        sys.exit(f"{name} is not set; run this through azd (azd deploy).")
    return value


def main() -> None:
    if not os.environ.get("FOUNDRY_PROJECT_ENDPOINT"):
        print("No Foundry project in this environment (FOUNDRY_ENABLED=false); skipping agent publish.")
        return

    subscription, resource_group = env("AZURE_SUBSCRIPTION_ID"), env("AZURE_RESOURCE_GROUP")
    function_app = env("SERVICE_API_NAME")
    credential = DefaultAzureCredential(exclude_interactive_browser_credential=True)

    key = ops.read_mcp_extension_key(credential, subscription, resource_group, function_app)
    connection = ops.put_mcp_connection(
        credential,
        subscription=subscription,
        resource_group=resource_group,
        account=env("FOUNDRY_ACCOUNT_NAME"),
        project=env("FOUNDRY_PROJECT_NAME"),
        connection_name=CONNECTION_NAME,
        target_url=ops.mcp_url(function_app),
        key=key,
    )
    print(f"Foundry connection ready: {connection}")

    metadata = {"environment": os.environ.get("AZURE_ENV_NAME", "")}
    if os.environ.get("GITHUB_SHA"):
        metadata["commit"] = os.environ["GITHUB_SHA"][:12]
    body = ops.build_agent_definition(
        model=env("FOUNDRY_MODEL_DEPLOYMENT"),
        server_url=ops.mcp_url(function_app),
        connection_name=CONNECTION_NAME,
        metadata=metadata,
    )
    version = ops.publish_agent_version(
        credential, project_endpoint=env("FOUNDRY_PROJECT_ENDPOINT"), agent_name=AGENT_NAME, body=body
    )
    print(f"Published agent {AGENT_NAME} version {version}.")


if __name__ == "__main__":
    main()
