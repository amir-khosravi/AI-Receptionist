# 0007. Provider secrets in Key Vault, read through Key Vault references

- Status: Accepted
- Date: 2026-12-16

## Context

`SMS_WEBHOOK_SECRET` was passed into Bicep as a parameter and written into a plain app
setting, and the Twilio auth token was set by hand in the portal. Both were visible to
anyone with read access to the Function App configuration and to the deployment history,
and CI would have needed the values to deploy.

## Decision

- `infra/app/keyvault.bicep` creates one Key Vault per environment, RBAC mode, soft delete
  (90 days and purge protection in prod; 7 days and no purge protection in dev, so dev can
  be torn down).
- The Function App's settings hold **Key Vault references**
  (`@Microsoft.KeyVault(VaultName=...;SecretName=sms-webhook-secret)`). The platform
  resolves them with the app's user-assigned identity, which has only *Key Vault Secrets User*.
- Bicep writes a secret only when a value is passed; otherwise the stored value is kept. The
  azd postprovision hook creates a random webhook secret if none exists. So CI deploys
  without ever knowing a secret, and rotation is `az keyvault secret set`, with no redeploy.
- The app fails closed: if a reference does not resolve, App Service leaves the reference
  text in the setting. `receptionist.util.secret_setting` treats that text as "unset", so
  the publicly known reference string can never work as an HMAC key.

## Alternatives considered

- GitHub secrets passed to Bicep on each deploy — the pipeline then holds every secret,
  and the values appear in deployment inputs.
- App settings marked as slot settings — still plain text in the configuration.
- Managed identity for the provider instead of a secret — the right answer where the
  provider supports it (ACS does, and `AcsSmsProvider` already uses it); Twilio does not.

## Consequences

- Reading a secret needs a role on the vault, and every read is in the vault's audit log.
- A missing secret shows as a Key Vault reference error on the Function App's
  configuration page and as signature failures, not as a silent fallback.
- The deployer is *Key Vault Secrets Officer* so the hook can create the first secret.

## Interview question this answers

"Where do your secrets live?" — In Key Vault. The app reads them with its managed identity
through Key Vault references, the pipeline never sees them, and rotation does not need a
deploy. If a reference fails, the code treats the secret as missing rather than using the
placeholder text.
