// Azure Managed Redis for the chat API state (sessions, turn locks, rate-limit counters).
//
// Entra ID only: access keys are disabled, and the chat API identity gets the built-in
// "default" data access policy. Nothing is persisted: every key the app writes has a TTL.
// Used in prod; dev runs Redis as a sidecar container (see chat.bicep).

@description('Cache name (globally unique)')
param name string
param location string = resourceGroup().location
param tags object = {}

@description('SKU: Balanced_B0 is the smallest tier and holds far more than chat state needs')
param skuName string = 'Balanced_B0'

@description('Object id of the identity that may read and write data')
param dataOwnerObjectId string

resource cache 'Microsoft.Cache/redisEnterprise@2025-07-01' = {
  name: name
  location: location
  tags: tags
  sku: {
    name: skuName
  }
  properties: {
    minimumTlsVersion: '1.2'
    publicNetworkAccess: 'Enabled'
  }
}

resource database 'Microsoft.Cache/redisEnterprise/databases@2025-07-01' = {
  parent: cache
  name: 'default'
  properties: {
    clientProtocol: 'Encrypted'
    port: 10000
    // One endpoint for clients that are not cluster-aware; the app uses single-key commands only.
    clusteringPolicy: 'EnterpriseCluster'
    // Only TTL keys exist, so evict the ones closest to expiry if memory ever runs out.
    evictionPolicy: 'VolatileLRU'
    accessKeysAuthentication: 'Disabled'
  }
}

resource dataAccess 'Microsoft.Cache/redisEnterprise/databases/accessPolicyAssignments@2025-07-01' = {
  parent: database
  name: 'chatapi'
  properties: {
    accessPolicyName: 'default'
    user: {
      objectId: dataOwnerObjectId
    }
  }
}

output hostName string = cache.properties.hostName
output url string = 'rediss://${cache.properties.hostName}:10000/0'
