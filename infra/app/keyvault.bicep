// Key Vault for provider secrets (SMS webhook secret, Twilio auth token).
//
// The Function App never sees a secret value at deploy time: its app settings
// hold Key Vault references (@Microsoft.KeyVault(...)) that the platform
// resolves with the app's user-assigned identity. Bicep writes a secret only
// when a value is passed in (first provision or rotation); a redeploy without
// the value leaves the stored secret alone, so CI never needs to know it.

@description('Key Vault name (3-24 characters, globally unique)')
param name string
param location string = resourceGroup().location
param tags object = {}

@description('prod turns on purge protection and the 90-day soft-delete window')
@allowed(['demo', 'dev', 'prod'])
param environmentType string

@description('Principal id of the Function App identity: gets Key Vault Secrets User (read only)')
param readerPrincipalId string

@description('Deployer that may set and rotate secrets (Key Vault Secrets Officer): it never reads them in CI, but the postprovision hook creates a missing webhook secret')
param officerPrincipalId string = ''

@allowed(['User', 'ServicePrincipal', 'Group'])
param officerPrincipalType string = 'User'

@description('Secrets to write, as name -> value. Empty values are skipped.')
@secure()
param secrets object = {}

var keyVaultSecretsUser = '4633458b-17de-408a-b874-0445c86b69e6'
var keyVaultSecretsOfficer = 'b86a8fe4-44ce-4948-aee5-eccb2c155cd7'

resource vault 'Microsoft.KeyVault/vaults@2024-11-01' = {
  name: name
  location: location
  tags: tags
  properties: {
    tenantId: tenant().tenantId
    sku: {
      family: 'A'
      name: 'standard'
    }
    // Azure RBAC instead of access policies: one permission model for the whole estate,
    // and role assignments are visible and auditable like every other grant.
    enableRbacAuthorization: true
    enableSoftDelete: true
    softDeleteRetentionInDays: environmentType == 'prod' ? 90 : 7
    // Purge protection cannot be turned off once on, so dev keeps it off to allow clean teardown.
    enablePurgeProtection: environmentType == 'prod' ? true : null
    publicNetworkAccess: 'Enabled'
    networkAcls: {
      defaultAction: 'Allow'
      bypass: 'AzureServices'
    }
  }
}

resource secret 'Microsoft.KeyVault/vaults/secrets@2024-11-01' = [
  for item in items(secrets): if (!empty(item.value)) {
    parent: vault
    name: item.key
    properties: {
      value: item.value
      contentType: 'text/plain'
    }
  }
]

resource readerRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(vault.id, readerPrincipalId, keyVaultSecretsUser)
  scope: vault
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', keyVaultSecretsUser)
    principalId: readerPrincipalId
    principalType: 'ServicePrincipal'
  }
}

resource officerRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (!empty(officerPrincipalId)) {
  name: guid(vault.id, officerPrincipalId, keyVaultSecretsOfficer)
  scope: vault
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', keyVaultSecretsOfficer)
    principalId: officerPrincipalId
    principalType: officerPrincipalType
  }
}

output name string = vault.name
output uri string = vault.properties.vaultUri
