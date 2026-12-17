// Chat API hosting: container registry, Container Apps environment and the chat container app.
//
// The app runs with a user-assigned identity that can pull from the registry (AcrPull) and call
// the Foundry agent (Azure AI User, assigned in foundry.bicep). No registry password, no keys.
// Before the first `azd deploy` there is no image yet, so a public placeholder image runs with the
// real configuration (port, env, sidecar) and no probes; `azd deploy` swaps in the real image, azd
// records it (SERVICE_CHAT_IMAGE_NAME), and the next provision keeps it and adds the probes.

param location string = resourceGroup().location
param tags object = {}

@allowed(['dev', 'prod'])
param environmentType string

param registryName string
param environmentName string
param appName string

@description('User-assigned identity of the chat API (created in main.bicep so Redis and Foundry can grant it access first)')
param identityId string
param identityClientId string
param identityPrincipalId string

@description('Log Analytics workspace that receives the container logs')
param logAnalyticsWorkspaceId string

@description('Image deployed by azd; empty before the first deploy')
param imageName string = ''

@description('Foundry project endpoint the chat API calls')
param foundryProjectEndpoint string

@description('Published agent name')
param agentName string

@description('Comma-separated browser origins allowed by CORS (the client website)')
param allowedOrigins string = ''

@description('Redis URL for prod (Azure Managed Redis, Entra sign-in). Empty runs Redis as a sidecar (dev).')
param managedRedisUrl string = ''

@description('Redis sidecar image for dev, pinned by digest')
param redisSidecarImage string = 'docker.io/library/redis:8.2-alpine@sha256:c2f846a0f0768d6b8049518442de3de14b71e07e12a1450fcb2573602ac0dcf3'

var isProd = environmentType == 'prod'
var deployed = !empty(imageName)
var sidecarRedis = empty(managedRedisUrl)
// AcrPull: pull images, nothing else.
var acrPull = '7f951dda-4ed3-4680-a7ca-43fe172d538d'

resource registry 'Microsoft.ContainerRegistry/registries@2025-04-01' = {
  name: registryName
  location: location
  tags: tags
  sku: {
    name: 'Basic'
  }
  properties: {
    adminUserEnabled: false // pulls use the managed identity; there is no registry password
    anonymousPullEnabled: false
  }
}

resource pullRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(registry.id, identityId, acrPull)
  scope: registry
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', acrPull)
    principalId: identityPrincipalId
    principalType: 'ServicePrincipal'
  }
}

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
      registries: [
        {
          server: registry.properties.loginServer
          identity: identityId
        }
      ]
    }
    template: {
      containers: sidecarRedis ? [chatContainer, redisSidecar] : [chatContainer]
      scale: {
        // Prod keeps one warm replica so a customer never waits for a cold start. With the dev sidecar,
        // state is per replica, so dev stays on one replica (and scales to zero when idle).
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
  dependsOn: [pullRole]
}

output appName string = app.name
output url string = 'https://${app.properties.configuration.ingress.fqdn}'
output registryEndpoint string = registry.properties.loginServer
output registryName string = registry.name
