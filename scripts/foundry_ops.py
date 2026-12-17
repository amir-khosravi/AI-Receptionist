"""Foundry and Function App operations shared by the azd hooks and the operator scripts.

Everything goes through Azure Resource Manager or the Foundry data plane with an
Entra token; no key is ever printed or written to disk. The one key involved, the
Function App's ``mcp_extension`` system key, is read from ARM and written straight
into the Foundry project connection, where only Foundry can use it.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import requests
from azure.core.credentials import TokenCredential

ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = ROOT / "agent"

ARM = "https://management.azure.com"
ARM_SCOPE = "https://management.azure.com/.default"
FOUNDRY_SCOPE = "https://ai.azure.com/.default"
WEB_API_VERSION = "2024-04-01"
CONNECTION_API_VERSION = "2025-06-01"
AGENTS_API_VERSION = "2025-11-15-preview"
TIMEOUT = 60


def _bearer(credential: TokenCredential, scope: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {credential.get_token(scope).token}"}


def mcp_url(function_app: str) -> str:
    return f"https://{function_app}.azurewebsites.net/runtime/webhooks/mcp"


def read_mcp_extension_key(
    credential: TokenCredential,
    subscription: str,
    resource_group: str,
    function_app: str,
    attempts: int = 12,
    delay_seconds: float = 10,
) -> str:
    """Read the Function App's ``mcp_extension`` system key from ARM.

    The key only exists once the Functions host has started with the MCP extension, which
    can take a minute after a fresh deploy, so this warms the host and retries.
    """
    url = (
        f"{ARM}/subscriptions/{subscription}/resourceGroups/{resource_group}"
        f"/providers/Microsoft.Web/sites/{function_app}/host/default/listkeys?api-version={WEB_API_VERSION}"
    )
    for attempt in range(1, attempts + 1):
        response = requests.post(url, headers=_bearer(credential, ARM_SCOPE), timeout=TIMEOUT)
        if response.ok:
            key = (response.json().get("systemKeys") or {}).get("mcp_extension", "")
            if len(key) >= 30:
                return key
        if attempt < attempts:
            # Any request starts the host; the MCP endpoint answers 401 without a key, which is fine.
            requests.get(mcp_url(function_app), timeout=TIMEOUT)
            time.sleep(delay_seconds)
    raise RuntimeError("The mcp_extension system key did not appear; check that the Function App started.")


def put_mcp_connection(
    credential: TokenCredential,
    *,
    subscription: str,
    resource_group: str,
    account: str,
    project: str,
    connection_name: str,
    target_url: str,
    key: str,
) -> dict[str, Any]:
    """Create or update the project connection that carries the MCP key as ``x-functions-key``."""
    url = (
        f"{ARM}/subscriptions/{subscription}/resourceGroups/{resource_group}"
        f"/providers/Microsoft.CognitiveServices/accounts/{account}/projects/{project}"
        f"/connections/{connection_name}?api-version={CONNECTION_API_VERSION}"
    )
    body = {
        "properties": {
            "category": "RemoteTool",
            "target": target_url,
            "authType": "CustomKeys",
            "credentials": {"keys": {"x-functions-key": key}},
            "isSharedToAll": False,
            "metadata": {"ApiType": "Azure", "description": "AI Receptionist MCP server (Azure Functions)"},
        }
    }
    response = requests.put(url, json=body, headers=_bearer(credential, ARM_SCOPE), timeout=TIMEOUT)
    if not response.ok:
        raise RuntimeError(
            f"Connection PUT failed: HTTP {response.status_code} {response.text[:300].replace(key, '<redacted>')}"
        )
    props = response.json().get("properties", {})
    return {"connection": connection_name, "category": props.get("category"), "authType": props.get("authType")}


def build_agent_definition(
    *, model: str, server_url: str, connection_name: str, metadata: dict[str, str] | None = None
) -> dict[str, Any]:
    """The agent version body: agent/agent-version.json as the template, agent/instructions.md as the prompt.

    instructions.md is the single source of the prompt; the JSON keeps the tool list and the
    description. Environment-specific values (model deployment, MCP URL, connection) are set here.
    """
    version = json.loads((AGENT_DIR / "agent-version.json").read_text(encoding="utf-8"))
    definition = version["definition"]
    definition["instructions"] = (AGENT_DIR / "instructions.md").read_text(encoding="utf-8")
    definition["model"] = model
    mcp_tools = [tool for tool in definition.get("tools", []) if tool.get("type") == "mcp"]
    if len(mcp_tools) != 1:
        raise ValueError("agent-version.json must define exactly one MCP tool")
    mcp_tools[0]["server_url"] = server_url
    mcp_tools[0]["project_connection_id"] = connection_name
    version["metadata"] = {**version.get("metadata", {}), **(metadata or {})}
    return version


def publish_agent_version(
    credential: TokenCredential, *, project_endpoint: str, agent_name: str, body: dict[str, Any]
) -> str:
    """Publish a new agent version and return its version id. Versions are immutable, so this never edits one."""
    url = f"{project_endpoint}/agents/{agent_name}/versions?api-version={AGENTS_API_VERSION}"
    response = requests.post(url, json=body, headers=_bearer(credential, FOUNDRY_SCOPE), timeout=TIMEOUT)
    if not response.ok:
        raise RuntimeError(f"Agent publish failed: HTTP {response.status_code} {response.text[:300]}")
    return str(response.json().get("version", "?"))
