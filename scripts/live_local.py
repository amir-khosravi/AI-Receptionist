"""Run the booking backend on this computer, connected to the real services.

Steps, in order (docs/LOCAL_LIVE.md explains each one):

    uv run scripts/live_local.py init       # ask for the settings, generate the keys, write .env.live
    uv run scripts/live_local.py azure      # model quota check, Foundry project, app registration for Outlook
    uv run scripts/live_local.py start      # storage, Functions and the public tunnel, in Docker
    uv run scripts/live_local.py outlook    # one sign-in; creates the technician calendars if missing
    uv run scripts/live_local.py whatsapp   # point Meta's webhook at this computer
    uv run scripts/live_local.py agent      # publish the agent with this computer as its MCP server
    uv run scripts/live_local.py check      # test every connection and say what is wrong
    uv run scripts/live_local.py chat       # the chat page, http://localhost:8787
    uv run scripts/live_local.py stop       # stop everything (data and sign-ins are kept)

Every step can be repeated. Settings and keys live only in the git-ignored .env.live and are never printed.
"""

from __future__ import annotations

import getpass
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, NoReturn

import requests

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env.live"
LOCAL = "http://127.0.0.1:7071"
META = "https://graph.facebook.com/v23.0"
TECHNICIANS = ("tech_john", "tech_sara", "tech_michael")
CONNECTION_NAME = "receptionist-local"
RESOURCE_GROUP = "rg-ai-receptionist-local"
LOCATION = "swedencentral"
MODEL, MODEL_VERSION = "gpt-5-mini", "2025-08-07"
# Thousands of tokens per minute. A quota, not a cost: one booking turn makes several model calls.
WANTED_CAPACITY, USABLE_CAPACITY = 50, 10

# name, question, hidden while typing
QUESTIONS = [
    ("MY_PHONE", "Your mobile number, with country code (like +393331234567)", False),
    ("NGROK_AUTHTOKEN", "ngrok authtoken", True),
    ("NGROK_DOMAIN", "ngrok domain (like name.ngrok-free.dev)", False),
    ("WHATSAPP_APP_ID", "Meta app ID", False),
    ("WHATSAPP_APP_SECRET", "Meta app secret", True),
    ("WHATSAPP_PHONE_NUMBER_ID", "WhatsApp phone number ID", False),
    ("WHATSAPP_BUSINESS_ACCOUNT_ID", "WhatsApp Business Account ID", False),
    ("WHATSAPP_ACCESS_TOKEN", "WhatsApp access token", True),
]
GENERATED = ("FUNCTIONS_MASTER_KEY", "MCP_EXTENSION_KEY", "SMS_WEBHOOK_SECRET", "WHATSAPP_VERIFY_TOKEN")


def fail(message: str) -> NoReturn:
    sys.exit(f"\nSTOP: {message}")


# --------------------------------------------------------------------------- #
# Settings file
# --------------------------------------------------------------------------- #


def load() -> dict[str, str]:
    if not ENV_FILE.exists():
        return {}
    pairs = (line.partition("=") for line in ENV_FILE.read_text(encoding="utf-8").splitlines() if "=" in line)
    return {key.strip(): value.strip().strip("'") for key, _, value in pairs if not key.lstrip().startswith("#")}


def save(values: dict[str, str]) -> None:
    # Single quotes: docker compose then takes the value literally, "$" included.
    lines = [f"{key}='{value}'" for key, value in values.items()]
    ENV_FILE.touch(mode=0o600)
    ENV_FILE.write_text("# Written by scripts/live_local.py. Holds secrets: never commit or share.\n" + "\n".join(lines) + "\n", encoding="utf-8")  # fmt: skip


def need(values: dict[str, str], *names: str, step: str) -> None:
    missing = [name for name in names if not values.get(name)]
    if missing:
        fail(f"{', '.join(missing)} not set yet. Run first: uv run scripts/live_local.py {step}")


def clean(name: str, value: str) -> str:
    value = value.strip().strip("'\"")
    if name == "NGROK_DOMAIN":
        value = value.removeprefix("https://").rstrip("/")
    if name == "MY_PHONE":
        value = re.sub(r"[\s().-]", "", value)
        if not re.fullmatch(r"\+\d{8,15}", value):
            raise ValueError("start with + and the country code")
    if re.search(r"[\s']", value):
        raise ValueError("no spaces or quotes")
    return value


def init() -> None:
    values = load()
    print("Press Enter to keep a value that is already set, or to skip one you do not have yet.")
    print("Secrets stay invisible while you paste them. That is normal.\n")
    for name, question, hidden in QUESTIONS:
        current = values.get(name, "")
        prompt = f"{question}{' [already set]' if current else ''}: "
        while True:
            answer = getpass.getpass(prompt) if hidden else input(prompt)
            if not answer.strip():
                break
            try:
                values[name] = clean(name, answer)
                break
            except ValueError as problem:
                print(f"  Not usable: {problem}.")
    for name in GENERATED:
        values.setdefault(name, secrets.token_urlsafe(32))
    values["SMS_PROVIDER"] = "whatsapp" if whatsapp_ready(values) else "mock"
    values["SMS_REAL_ALLOWLIST"] = values.get("MY_PHONE", "")
    save(values)
    print(f"\nSaved to {ENV_FILE.name}. Messages: {values['SMS_PROVIDER']}.")
    print("If the backend is already running, run `start` again to use the new values.")


def whatsapp_ready(values: dict[str, str]) -> bool:
    return all(values.get(n) for n in ("WHATSAPP_PHONE_NUMBER_ID", "WHATSAPP_ACCESS_TOKEN", "WHATSAPP_APP_SECRET"))


# --------------------------------------------------------------------------- #
# Azure: Foundry project and the app registration used for Outlook
# --------------------------------------------------------------------------- #


def az(*args: str) -> Any:
    exe = shutil.which("az")
    if not exe:
        fail("the Azure CLI is not installed: https://aka.ms/installazurecliwindows")
    done = subprocess.run([exe, *args, "--only-show-errors", "-o", "json"], capture_output=True, text=True)
    if done.returncode:
        fail(f"az {' '.join(args[:3])} failed:\n{done.stderr.strip()[-1500:]}")
    return json.loads(done.stdout) if done.stdout.strip() else None


def model_quota() -> int:
    """Unused quota for the model on this subscription, in thousands of tokens per minute."""
    for row in az("cognitiveservices", "usage", "list", "-l", LOCATION) or []:
        if row["name"]["value"].lower().endswith(f".globalstandard.{MODEL}"):
            return int(row["limit"] - row["currentValue"])
    return 0


def azure() -> None:
    values = load()
    account = az("account", "show")
    print(f"Subscription: {account['name']}")
    az("provider", "register", "-n", "Microsoft.CognitiveServices", "--wait")

    if not values.get("FOUNDRY_ACCOUNT"):
        quota = model_quota()
        print(f"{MODEL} quota available in {LOCATION}: {quota}k tokens per minute")
        if quota < USABLE_CAPACITY:
            fail(f"the subscription has too little quota for {MODEL}. Nothing was created.")
        values["FOUNDRY_CAPACITY"] = str(min(quota, WANTED_CAPACITY))
        values["FOUNDRY_ACCOUNT"] = f"airec-local-{secrets.token_hex(4)}"
        save(values)

    print("Creating the Foundry project and the model deployment (a few minutes)...")
    az("group", "create", "-n", RESOURCE_GROUP, "-l", LOCATION)
    user = az("ad", "signed-in-user", "show")
    parameters = {
        "accountName": values["FOUNDRY_ACCOUNT"],
        "projectName": "receptionist",
        "location": LOCATION,
        "modelName": MODEL,
        "modelVersion": MODEL_VERSION,
        "modelCapacity": values["FOUNDRY_CAPACITY"],
        "deployerPrincipalId": user["id"],
    }
    template = str(ROOT / "infra" / "app" / "foundry.bicep")
    az("deployment", "group", "create", "-g", RESOURCE_GROUP, "-n", "foundry", "--template-file", template,
       "--parameters", *(f"{key}={value}" for key, value in parameters.items()))  # fmt: skip
    outputs = az("deployment", "group", "show", "-g", RESOURCE_GROUP, "-n", "foundry")["properties"]["outputs"]
    values.update(
        AZURE_SUBSCRIPTION_ID=account["id"],
        FOUNDRY_PROJECT=outputs["projectName"]["value"],
        FOUNDRY_PROJECT_ENDPOINT=outputs["projectEndpoint"]["value"],
        FOUNDRY_MODEL_DEPLOYMENT=outputs["modelDeploymentName"]["value"],
    )
    save(values)

    if not values.get("GRAPH_CLIENT_ID"):
        print("Registering the app that Outlook sign-in uses...")
        app = az("ad", "app", "create", "--display-name", "AI Receptionist (local)",
                 "--sign-in-audience", "AzureADandPersonalMicrosoftAccount", "--requested-access-token-version", "2",
                 "--is-fallback-public-client", "true", "--public-client-redirect-uris", "http://localhost")  # fmt: skip
        values["GRAPH_CLIENT_ID"] = app["appId"]
        save(values)
    print("Azure is ready.")


# --------------------------------------------------------------------------- #
# The local stack
# --------------------------------------------------------------------------- #


def compose(*args: str) -> None:
    if not shutil.which("docker"):
        fail("Docker is not installed: https://www.docker.com/products/docker-desktop/")
    command = ["docker", "compose", "--env-file", str(ENV_FILE), "-f", str(ROOT / "compose.live.yaml"), *args]
    if subprocess.run(command, cwd=ROOT).returncode:
        fail("docker compose failed (is Docker Desktop running?)")


def master(values: dict[str, str]) -> dict[str, str]:
    return {"x-functions-key": values["FUNCTIONS_MASTER_KEY"]}


def start() -> None:
    values = load()
    need(values, "MY_PHONE", "NGROK_AUTHTOKEN", "NGROK_DOMAIN", *GENERATED, step="init")
    compose("up", "--build", "--detach")
    print("Waiting for the backend...")
    for _ in range(60):
        try:
            if (
                requests.get(f"{LOCAL}/admin/host/status", headers=master(values), timeout=5).json()["state"]
                == "Running"
            ):
                break
        except (requests.RequestException, ValueError, KeyError):
            pass
        time.sleep(2)
    else:
        fail("the backend did not start. Logs: docker logs ai-receptionist-live-functions-1")
    # Every technician is reached on your phone, so you can answer for whoever gets the job.
    seeded = requests.post(
        f"{LOCAL}/api/ops/seed",
        headers=master(values),
        json={"overwrite": True, "phones": dict.fromkeys(TECHNICIANS, values["MY_PHONE"])},
        timeout=60,
    )
    if not seeded.ok:
        fail(f"could not store the technicians (HTTP {seeded.status_code})")
    print("Backend running. All three technicians use your phone number.")


def stop() -> None:
    compose("down")


def outlook() -> None:
    values = load()
    need(values, "GRAPH_CLIENT_ID", step="azure")
    script = str(ROOT / "scripts" / "authorize_outlook.py")
    arguments = ["--client-id", values["GRAPH_CLIENT_ID"], "--storage-connection-string", "UseDevelopmentStorage=true"]
    raise SystemExit(subprocess.run([sys.executable, script, *arguments, "--create-calendars"]).returncode)


# --------------------------------------------------------------------------- #
# WhatsApp and the agent: point both at the tunnel
# --------------------------------------------------------------------------- #


def meta(method: str, path: str, token: str, **data: str) -> dict[str, Any]:
    response = requests.request(
        method, f"{META}/{path}", headers={"Authorization": f"Bearer {token}"}, data=data, timeout=60
    )
    body = response.json() if response.content else {}
    if not response.ok:
        error = body.get("error", {})
        raise RuntimeError(f"Meta answered {response.status_code}, code {error.get('code')}: {error.get('message')}")
    return body


def whatsapp() -> None:
    values = load()
    need(values, "WHATSAPP_APP_ID", "WHATSAPP_APP_SECRET", "WHATSAPP_BUSINESS_ACCOUNT_ID", "WHATSAPP_ACCESS_TOKEN",
         step="init")  # fmt: skip
    try:
        meta(
            "POST",
            f"{values['WHATSAPP_APP_ID']}/subscriptions",
            f"{values['WHATSAPP_APP_ID']}|{values['WHATSAPP_APP_SECRET']}",
            object="whatsapp_business_account",
            callback_url=f"https://{values['NGROK_DOMAIN']}/api/sms/inbound",
            verify_token=values["WHATSAPP_VERIFY_TOKEN"],
            fields="messages",
        )
        meta("POST", f"{values['WHATSAPP_BUSINESS_ACCOUNT_ID']}/subscribed_apps", values["WHATSAPP_ACCESS_TOKEN"])
    except RuntimeError as problem:
        fail(str(problem))
    print("WhatsApp replies now reach this computer.")


def agent() -> None:
    values = load()
    need(values, "FOUNDRY_PROJECT_ENDPOINT", step="azure")
    need(values, "NGROK_DOMAIN", "MCP_EXTENSION_KEY", step="init")
    from azure.identity import AzureCliCredential

    sys.path.insert(0, str(ROOT / "scripts"))
    import foundry_ops as ops

    credential = AzureCliCredential(process_timeout=60)
    url = f"https://{values['NGROK_DOMAIN']}/runtime/webhooks/mcp"
    ops.put_mcp_connection(
        credential,
        subscription=values["AZURE_SUBSCRIPTION_ID"],
        resource_group=RESOURCE_GROUP,
        account=values["FOUNDRY_ACCOUNT"],
        project=values["FOUNDRY_PROJECT"],
        connection_name=CONNECTION_NAME,
        target_url=url,
        key=values["MCP_EXTENSION_KEY"],
    )
    body = ops.build_agent_definition(
        model=values["FOUNDRY_MODEL_DEPLOYMENT"],
        server_url=url,
        connection_name=CONNECTION_NAME,
        metadata={"environment": "local"},
    )
    version = ops.publish_agent_version(
        credential,
        project_endpoint=values["FOUNDRY_PROJECT_ENDPOINT"],
        agent_name="Plumbing-Service-Coordinator",
        body=body,
    )
    print(f"Published agent version {version}.")


# --------------------------------------------------------------------------- #
# Checks and the chat page
# --------------------------------------------------------------------------- #


def list_tools(base: str, key: str | None) -> tuple[int, int]:
    """(HTTP status, number of MCP tools) of the MCP endpoint under ``base``."""
    headers = {"Accept": "application/json, text/event-stream"} | ({"x-functions-key": key} if key else {})
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    response = requests.post(f"{base}/runtime/webhooks/mcp", json=request, headers=headers, timeout=30)
    return response.status_code, response.text.count('"inputSchema"')


def check() -> None:
    values = load()
    need(values, *GENERATED, "NGROK_DOMAIN", step="init")
    public = f"https://{values['NGROK_DOMAIN']}"
    failures = 0

    def report(name: str, problem: str) -> None:
        nonlocal failures
        failures += bool(problem)
        print(f"  {'FAIL' if problem else 'ok  '}  {name}{': ' + problem if problem else ''}")

    def run(name: str, test: Any) -> None:
        try:
            report(name, test())
        except (requests.RequestException, RuntimeError, ValueError, KeyError) as exc:
            report(name, str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__)

    def outlook_ok() -> str:
        body = requests.get(f"{LOCAL}/api/status", headers=master(values), timeout=60).json()
        if not body["outlook_connected"]:
            return f"{body.get('error')} (run `outlook`)"
        return f"missing calendars {body['missing_calendars']} (run `outlook`)" if body["missing_calendars"] else ""

    def tools_ok(base: str, key: str | None) -> str:
        status, tools = list_tools(base, key)
        if key is None:
            return "" if status == 401 else f"answered {status} without a key, expected 401"
        return "" if (status, tools) == (200, 10) else f"HTTP {status}, {tools} tools"

    def whatsapp_ok() -> str:
        if not whatsapp_ready(values):
            return "not set up, messages are only recorded (run `init`)"
        meta("GET", values["WHATSAPP_PHONE_NUMBER_ID"], values["WHATSAPP_ACCESS_TOKEN"])
        return ""

    run("Booking tools on this computer", lambda: tools_ok(LOCAL, values["MCP_EXTENSION_KEY"]))
    run("Booking tools through the tunnel", lambda: tools_ok(public, values["MCP_EXTENSION_KEY"]))
    run("Tunnel refuses callers without the key", lambda: tools_ok(public, None))
    run("Outlook", outlook_ok)
    run("WhatsApp token", whatsapp_ok)
    report("Foundry project", "" if values.get("FOUNDRY_PROJECT_ENDPOINT") else "not created (run `azure`)")
    if failures:
        fail(f"{failures} check(s) failed.")
    print("Everything is connected.")


def chat() -> None:
    values = load()
    need(values, "FOUNDRY_PROJECT_ENDPOINT", step="azure")
    built_site = ROOT / "web" / "site" / "dist"
    page = built_site if built_site.is_dir() else ROOT / "web" / "test_client"
    environment = os.environ | {
        "CHAT_FOUNDRY_PROJECT_ENDPOINT": values["FOUNDRY_PROJECT_ENDPOINT"],
        "CHAT_TEST_CLIENT_DIR": os.environ.get("CHAT_TEST_CLIENT_DIR", str(page)),
    }
    print("Open http://localhost:8787 (Ctrl+C stops the chat page)")
    command = [sys.executable, "-m", "uvicorn", "chat_api.main:create", "--factory", "--port", "8787"]
    raise SystemExit(subprocess.run(command, cwd=ROOT, env=environment).returncode)


STEPS = {f.__name__: f for f in (init, azure, start, outlook, whatsapp, agent, check, chat, stop)}


def main() -> None:
    if len(sys.argv) != 2 or sys.argv[1] not in STEPS:
        sys.exit(__doc__)
    STEPS[sys.argv[1]]()


if __name__ == "__main__":
    main()
