// Chat API hosting: Container Apps environment and the chat container app.
//
// The image is the public one the deploy workflow publishes to GitHub Container Registry
// (ghcr.io, free for public images), pinned by digest and passed in as `imageName`; there is no
// registry resource to pay for and no registry credential. The app's user-assigned identity calls
// the Foundry agent (Azure AI User, assigned in foundry.bicep) and signs in to managed Redis.
// Without an image (a local `azd up` before anything was published) a public placeholder runs
// with the real port and settings and no probes.

param location string = resourceGroup().location
param tags object = {}

@allowed(['demo', 'dev', 'prod'])
param environmentType string

param environmentName string
param appName string

@description('User-assigned identity of the chat API (created in main.bicep so Redis and Foundry can grant it access first)')
param identityId string
param identityClientId string
param identityPrincipalId string

@description('Log Analytics workspace that receives the container logs')
param logAnalyticsWorkspaceId string

@description('Chat API image pinned by digest (ghcr.io/...@sha256:...); empty runs a placeholder')
param imageName string = ''

@description('Foundry project endpoint the chat API calls')
param foundryProjectEndpoint string

@description('Published agent name')
param agentName string

@description('Comma-separated browser origins allowed by CORS (the client website)')
param allowedOrigins string = ''

@description('Agent turns per UTC day across all visitors; 0 is unlimited. Bounds model spend for a public demo.')
param dailyTurnLimit int = 0

@description('Redis URL for prod (Azure Managed Redis, Entra sign-in). Empty runs Redis as a sidecar (dev).')
param managedRedisUrl string = ''

@description('Redis sidecar image for dev, pinned by digest')
param redisSidecarImage string = 'docker.io/library/redis:8.2-alpine@sha256:c2f846a0f0768d6b8049518442de3de14b71e07e12a1450fcb2573602ac0dcf3'

var isProd = environmentType == 'prod'
var deployed = !empty(imageName)
var sidecarRedis = empty(managedRedisUrl)

resource environment 'Microsoft.App/managedEnvironments@2025-07-01' = {
  name: environmentName
  location: location
  tags: tags
  properties: {
    // Logs go through the diagnostic setting below, so no workspace key is passed to the environment.
    appLogsConfiguration: {
      destination: 'azure-monitor'
    }
    workloadProfiles: [
      {
        name: 'Consumption'
        workloadProfileType: 'Consumption'
      }
    ]
  }
}

resource environmentLogs 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'logs-to-workspace'
  scope: environment
  properties: {
    workspaceId: logAnalyticsWorkspaceId
    logs: [
      {
        categoryGroup: 'allLogs'
        enabled: true
      }
    ]
  }
}

var chatEnv = concat(
  [
    { name: 'CHAT_ENVIRONMENT', value: environmentType }
    { name: 'CHAT_AGENT', value: 'foundry' }
    { name: 'CHAT_FOUNDRY_PROJECT_ENDPOINT', value: foundryProjectEndpoint }
    { name: 'CHAT_AGENT_NAME', value: agentName }
    { name: 'CHAT_ALLOWED_ORIGINS', value: allowedOrigins }
    // The ingress appends the caller's address to X-Forwarded-For; entries left of it are client-written.
    { name: 'CHAT_TRUSTED_PROXY_HOPS', value: '1' }
    { name: 'CHAT_DAILY_TURN_LIMIT', value: string(dailyTurnLimit) }
    // Selects the user-assigned identity for DefaultAzureCredential (Foundry and Redis tokens).
    { name: 'AZURE_CLIENT_ID', value: identityClientId }
  ],
  sidecarRedis
    ? [
        { name: 'CHAT_REDIS_URL', value: 'redis://localhost:6379/0' }
      ]
    : [
        { name: 'CHAT_REDIS_URL', value: managedRedisUrl }
        { name: 'CHAT_REDIS_AUTH', value: 'entra' }
        { name: 'CHAT_REDIS_ENTRA_OBJECT_ID', value: identityPrincipalId }
      ]
)

var probes = [
  {
    type: 'Liveness'
    httpGet: { path: '/healthz', port: 8000 }
    periodSeconds: 30
    failureThreshold: 3
  }
  {
    type: 'Readiness'
    httpGet: { path: '/readyz', port: 8000 }
    periodSeconds: 10
    failureThreshold: 3
  }
]

var chatContainer = {
  name: 'chat-api'
  image: deployed ? imageName : 'mcr.microsoft.com/k8se/quickstart:latest'
  env: chatEnv
  resources: {
    cpu: json('0.5')
    memory: '1Gi'
  }
  probes: deployed ? probes : []
}

// Dev only: sessions live as long as the replica, which is fine for test conversations.
var redisSidecar = {
  name: 'redis'
  image: redisSidecarImage
  command: ['redis-server', '--save', '', '--appendonly', 'no', '--bind', '127.0.0.1', '--maxmemory', '64mb', '--maxmemory-policy', 'volatile-lru']
  resources: {
    cpu: json('0.25')
    memory: '0.5Gi'
  }
}

resource app 'Microsoft.App/containerApps@2025-07-01' = {
  name: appName
  location: location
  tags: union(tags, { 'azd-service-name': 'chat' })
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${identityId}': {}
    }
  }
  properties: {
    environmentId: environment.id
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        external: true
        targetPort: 8000
        transport: 'auto'
        allowInsecure: false
      }
    }
    template: {
      containers: sidecarRedis ? [chatContainer, redisSidecar] : [chatContainer]
      scale: {
        // Prod keeps one warm replica so a customer never waits for a cold start. With the Redis sidecar
        // (demo, dev) state is per replica, so the app stays on one replica and scales to zero when idle.
        minReplicas: isProd ? 1 : 0
        maxReplicas: sidecarRedis ? 1 : 5
        rules: [
          {
            name: 'http'
            http: {
              metadata: {
                concurrentRequests: '30'
              }
            }
          }
        ]
      }
    }
  }
}

output appName string = app.name
output url string = 'https://${app.properties.configuration.ingress.fqdn}'
