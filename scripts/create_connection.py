"""Create or rotate the Foundry project connection that holds the MCP key, by hand.

Environments built by azd do this in the postdeploy hook (scripts/hooks/postdeploy.py).
This script is for a Foundry project managed outside azd: it reads the Function App's
``mcp_extension`` system key from ARM and stores it in the project connection
``nexroza-calendar-mcp`` as the ``x-functions-key`` header (category RemoteTool, auth
CustomKeys). The key is never printed. Re-run after rotating the Function key.

Requires: az login with rights on both resource groups.
    uv run scripts/create_connection.py
"""

from __future__ import annotations

import json
import os
import sys

from azure.identity import AzureCliCredential

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import deployconf as cfg
import foundry_ops as ops

CONNECTION_NAME = "nexroza-calendar-mcp"


def main() -> None:
    cfg.require(
        "AZURE_SUBSCRIPTION_ID",
        "FOUNDRY_RESOURCE_GROUP",
        "FOUNDRY_ACCOUNT",
        "FOUNDRY_PROJECT",
        "NEXROZA_RESOURCE_GROUP",
        "NEXROZA_FUNCTION_APP",
    )
    credential = AzureCliCredential()
    key = ops.read_mcp_extension_key(credential, cfg.SUBSCRIPTION, cfg.RG, cfg.APP, attempts=1)
    result = ops.put_mcp_connection(
        credential,
        subscription=cfg.SUBSCRIPTION,
        resource_group=cfg.FOUNDRY_RG,
        account=cfg.FOUNDRY_ACCOUNT,
        project=cfg.FOUNDRY_PROJECT,
        connection_name=CONNECTION_NAME,
        target_url=cfg.MCP_URL,
        key=key,
    )
    print(json.dumps({**result, "target": cfg.MCP_URL}, indent=2))
    print("Key stored in the Foundry connection (not shown).")


if __name__ == "__main__":
    main()
