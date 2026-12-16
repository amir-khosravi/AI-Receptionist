"""azd postprovision hook: make sure the SMS webhook secret exists in Key Vault.

The Function App reads SMS_WEBHOOK_SECRET through a Key Vault reference. On a new
environment nobody has set the secret yet, so this creates a random one. It never
overwrites an existing secret and never prints a value. Rotate with:
    az keyvault secret set --vault-name <vault> --name sms-webhook-secret --value <new>
"""

from __future__ import annotations

import os
import secrets
import sys
import time

import requests
from azure.identity import DefaultAzureCredential

SECRET_NAME = "sms-webhook-secret"
API_VERSION = "7.4"


def main() -> None:
    vault = os.environ.get("AZURE_KEY_VAULT_NAME")
    if not vault:
        sys.exit("AZURE_KEY_VAULT_NAME is not set; run this through azd (azd provision).")
    credential = DefaultAzureCredential(exclude_interactive_browser_credential=True)
    headers = {"Authorization": f"Bearer {credential.get_token('https://vault.azure.net/.default').token}"}
    url = f"https://{vault}.vault.azure.net/secrets/{SECRET_NAME}"

    # The Secrets Officer role may still be propagating right after the first provision.
    for _ in range(12):
        response = requests.get(f"{url}?api-version={API_VERSION}", headers=headers, timeout=30)
        if response.status_code != 403:
            break
        print("Waiting for the Key Vault role assignment to propagate...")
        time.sleep(10)

    if response.ok:
        print(f"Key Vault secret '{SECRET_NAME}' exists; left unchanged.")
        return
    if response.status_code != 404:
        sys.exit(f"Could not read Key Vault secret metadata: HTTP {response.status_code}")

    body = {"value": secrets.token_urlsafe(32), "contentType": "text/plain"}
    created = requests.put(f"{url}?api-version={API_VERSION}", json=body, headers=headers, timeout=30)
    if not created.ok:
        sys.exit(f"Could not create Key Vault secret: HTTP {created.status_code}")
    print(f"Created a random '{SECRET_NAME}' in Key Vault (value not shown).")


if __name__ == "__main__":
    main()
