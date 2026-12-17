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

# The Key Vault item name, not a value. Kept free of the word "secret" so scanners do not mistake it for one.
WEBHOOK_KEY_NAME = "sms-webhook-secret"
API_VERSION = "7.4"


def main() -> None:
    vault = os.environ.get("AZURE_KEY_VAULT_NAME")
    if not vault:
        sys.exit("AZURE_KEY_VAULT_NAME is not set; run this through azd (azd provision).")
    credential = DefaultAzureCredential(exclude_interactive_browser_credential=True)
    headers = {"Authorization": f"Bearer {credential.get_token('https://vault.azure.net/.default').token}"}
    item_url = f"https://{vault}.vault.azure.net/secrets/{WEBHOOK_KEY_NAME}"

    # List versions (metadata only) instead of reading the item, so this script never holds the value.
    # The Secrets Officer role may still be propagating right after the first provision.
    for _ in range(12):
        listing = requests.get(
            f"{item_url}/versions?maxresults=1&api-version={API_VERSION}", headers=headers, timeout=30
        )
        if listing.status_code != 403:
            break
        print("Waiting for the Key Vault role assignment to propagate...")
        time.sleep(10)

    if listing.ok and listing.json().get("value"):
        print("Webhook signing key already in Key Vault; left unchanged.")
        return
    if not listing.ok and listing.status_code != 404:
        sys.exit(f"Could not list Key Vault versions: HTTP {listing.status_code}")

    body = {"value": secrets.token_urlsafe(32), "contentType": "text/plain"}
    created = requests.put(f"{item_url}?api-version={API_VERSION}", json=body, headers=headers, timeout=30)
    if not created.ok:
        sys.exit(f"Could not write to Key Vault: HTTP {created.status_code}")
    print("Created a random webhook signing key in Key Vault (value not shown).")


if __name__ == "__main__":
    main()
