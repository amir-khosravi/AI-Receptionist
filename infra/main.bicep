targetScope = 'subscription'

@minLength(1)
@maxLength(64)
@description('Name of the environment which is used to generate a short unique hash used in all resources.')
param environmentName string

@description('demo, dev or prod. Sizes, retention, purge protection, alert severity, deployer data access and cost limits follow from it (see infra/env/*.env).')
@allowed(['demo', 'dev', 'prod'])
param environmentType string = 'dev'

@description('References application or service contact information from a Service or Asset Management database')
param serviceManagementReference string = ''

@description('Comma-separated list of client application IDs to pre-authorize for accessing the MCP API (optional)')
param preAuthorizedClientIds string = ''

@description('OAuth2 delegated permissions for App Service Authentication login flow')
param delegatedPermissions array = ['User.Read']

@description('Client ID of the "Nexroza Plumbing Calendar MCP" Entra app used for delegated Outlook access (public client, no secret)')
param graphClientId string = ''

@description('SMS provider used by the service-request workflow: mock | twilio | acs')
@allowed(['mock', 'twilio', 'acs'])
param smsProvider string = 'mock'

@description('Shared secret that signs inbound SMS webhooks (mock HMAC / ACS Event Grid key). Written to Key Vault when set; leave empty on redeploys to keep the stored value. Never logged.')
@secure()
param smsWebhookSecret string = ''

@description('Twilio auth token. Written to Key Vault when set; leave empty on redeploys to keep the stored value.')
@secure()
param twilioAuthToken string = ''

@description('Twilio account SID (not a secret)')
param twilioAccountSid string = ''

@description('Twilio sending number in E.164 (not a secret)')
param twilioFromNumber string = ''

@description('Public https base URL that provider webhook signatures are computed over (optional)')
param publicBaseUrl string = ''

@description('Email address for alerts. Empty skips the alert rules (for throwaway environments).')
param alertEmail string = ''

@description('Create the Foundry account, project and model deployment. false keeps an existing Foundry project managed outside this template.')
param foundryEnabled bool = true

@description('Region for Foundry. Model availability differs by region, so it is separate from the Function App region.')
param foundryLocation string = 'eastus2'

@description('Model the agent runs on; the deployment is named after it')
param foundryModelName string = 'gpt-5-mini'
param foundryModelVersion string = '2025-08-07'

@description('Model capacity in thousands of tokens per minute')
param foundryModelCapacity int = 50

@description('Minutes a technician has to answer an SMS request before the next technician is tried')
param technicianReplyTimeoutMinutes int = 30

@description('Maximum technicians contacted per request before it is marked failed')
param maxTechnicianAttempts int = 3

@description('Hours a proposed time is held for customer confirmation')
param bookingHoldHours int = 12

@description('Minutes on-call technicians have to answer an emergency request')
param emergencyReplyTimeoutMinutes int = 5

@description('Technicians texted at the same time for an emergency')
param emergencyFanout int = 2

@description('Minutes a proposed emergency time is held for customer confirmation')
param emergencyHoldMinutes int = 60

@description('Owner mobile number (E.164) for emergency alerts; empty turns the alert off')
param ownerAlertPhone string = ''

@description('Browser origins allowed to call the chat API (comma-separated, e.g. https://www.example.com)')
param chatAllowedOrigins string = ''

@description('Foundry project endpoint for the chat API when foundryEnabled is false (a project managed outside this template). Its identity must then be granted Azure AI User there by hand.')
param existingFoundryProjectEndpoint string = ''

@description('Chat API image pinned by digest, published by the deploy workflow (ghcr.io/...@sha256:...); empty runs a placeholder')
param chatImageName string = ''

@description('Agent turns per UTC day across all chat visitors; 0 is unlimited')
param chatDailyTurnLimit int = 0

@description('Comma-separated E.164 numbers that receive real SMS; every other message is only recorded (demo mode). Personal data: set it from a GitHub secret, never in infra/env.')
param smsRealAllowlist string = ''

@description('Monthly cost budget for the resource group, in the billing currency; 0 skips the budget')
param budgetMonthlyAmount int = 0

@description('Business name used in customer text messages')
param brandName string = 'Nexroza Plumbing'

@description('App Service Authentication behaviour for unauthenticated requests. The MCP endpoint is protected by the Functions system key instead, so anonymous must be allowed at the platform layer.')
@allowed(['AllowAnonymous', 'Return401'])
param unauthenticatedClientAction string = 'AllowAnonymous'

@minLength(1)
@description('Primary location for all resources & Flex Consumption Function App')
@allowed([
  'australiaeast'
  'australiasoutheast'
  'brazilsouth'
  'canadacentral'
  'centralindia'
  'centralus'
  'eastasia'
  'eastus'
  'eastus2'
  'eastus2euap'
  'francecentral'
  'germanywestcentral'
  'italynorth'
  'japaneast'
  'koreacentral'
  'northcentralus'
  'northeurope'
  'norwayeast'
  'southafricanorth'
  'southcentralus'
  'southeastasia'
  'southindia'
  'spaincentral'
  'swedencentral'
  'uaenorth'
  'uksouth'
  'ukwest'
  'westcentralus'
  'westeurope'
  'westus'
  'westus2'
  'westus3'
])
@metadata({
  azd: {
    type: 'location'
  }
})
param location string
param vnetEnabled bool
param apiServiceName string = ''
param apiUserAssignedIdentityName string = ''
param applicationInsightsName string = ''
param appServicePlanName string = ''
param logAnalyticsName string = ''
param resourceGroupName string = ''
param storageAccountName string = ''
param vNetName string = ''
@description('Object id of the deployer: a person running azd locally, or the CI service principal. Gets the data-plane roles needed to publish the agent, plus storage and Key Vault access in dev only.')
param principalId string = deployer().objectId

@description('Type of principalId. CI sets ServicePrincipal.')
@allowed(['User', 'ServicePrincipal'])
param principalType string = 'User'

var abbrs = loadJsonContent('./abbreviations.json')
var resourceToken = toLower(uniqueString(subscription().id, environmentName, location))
var tags = { 'azd-env-name': environmentName, environment: environmentType }
var isProd = environmentType == 'prod'
var keyVaultName = '${abbrs.keyVaultVaults}${resourceToken}'
// Key Vault reference syntax; the platform resolves it with the app identity (keyVaultReferenceIdentity).
var kvRef = '@Microsoft.KeyVault(VaultName=${keyVaultName};SecretName='
var functionAppName = !empty(apiServiceName) ? apiServiceName : '${abbrs.webSitesFunctions}api-${resourceToken}'
var deploymentStorageContainerName = 'app-package-${take(functionAppName, 32)}-${take(toLower(uniqueString(functionAppName, resourceToken)), 7)}'

// Convert comma-separated string to array for pre-authorized client IDs
var preAuthorizedClientIdsArray = !empty(preAuthorizedClientIds) ? map(split(preAuthorizedClientIds, ','), clientId => trim(clientId)) : []

// Organize resources in a resource group
resource rg 'Microsoft.Resources/resourceGroups@2021-04-01' = {
  name: !empty(resourceGroupName) ? resourceGroupName : '${abbrs.resourcesResourceGroups}${environmentName}'
  location: location
  tags: tags
}

// User assigned managed identity to be used by the function app to reach storage and other dependencies
// Assign specific roles to this identity in the RBAC module
module apiUserAssignedIdentity 'br/public:avm/res/managed-identity/user-assigned-identity:0.4.1' = {
  name: 'apiUserAssignedIdentity'
  scope: rg
  params: {
    location: location
    tags: tags
    name: !empty(apiUserAssignedIdentityName) ? apiUserAssignedIdentityName : '${abbrs.managedIdentityUserAssignedIdentities}api-${resourceToken}'
  }
}

// Create an App Service Plan to group applications under the same payment plan and SKU
module appServicePlan 'br/public:avm/res/web/serverfarm:0.1.1' = {
  name: 'appserviceplan'
  scope: rg
  params: {
    name: !empty(appServicePlanName) ? appServicePlanName : '${abbrs.webServerFarms}${resourceToken}'
    sku: {
      name: 'FC1'
      tier: 'FlexConsumption'
    }
    reserved: true
    location: location
    tags: tags
  }
}

module api './app/api.bicep' = {
  name: 'api'
  scope: rg
  params: {
    name: functionAppName
    location: location
    tags: tags
    applicationInsightsName: appInsights.outputs.name
    appServicePlanId: appServicePlan.outputs.resourceId
    runtimeName: 'python'
    runtimeVersion: '3.13'
    storageAccountName: storage.outputs.name
    enableBlob: storageEndpointConfig.enableBlob
    enableQueue: storageEndpointConfig.enableQueue
    enableTable: storageEndpointConfig.enableTable
    deploymentStorageContainerName: deploymentStorageContainerName
    identityId: apiUserAssignedIdentity.outputs.resourceId
    identityClientId: apiUserAssignedIdentity.outputs.clientId
    maximumInstanceCount: isProd ? 40 : 10
    appSettings: union(
      !empty(graphClientId) ? { GRAPH_CLIENT_ID: graphClientId } : {},
      !empty(publicBaseUrl) ? { PUBLIC_BASE_URL: publicBaseUrl } : {},
      smsProvider == 'twilio'
        ? {
            TWILIO_ACCOUNT_SID: twilioAccountSid
            TWILIO_FROM_NUMBER: twilioFromNumber
            TWILIO_AUTH_TOKEN: '${kvRef}twilio-auth-token)'
          }
        : {},
      !empty(ownerAlertPhone) ? { OWNER_ALERT_PHONE: ownerAlertPhone } : {},
      !empty(smsRealAllowlist) ? { SMS_REAL_ALLOWLIST: smsRealAllowlist } : {},
      {
        SMS_WEBHOOK_SECRET: '${kvRef}sms-webhook-secret)'
        SMS_PROVIDER: smsProvider
        TECHNICIAN_REPLY_TIMEOUT_MINUTES: string(technicianReplyTimeoutMinutes)
        MAX_TECHNICIAN_ATTEMPTS: string(maxTechnicianAttempts)
        BOOKING_HOLD_HOURS: string(bookingHoldHours)
        EMERGENCY_REPLY_TIMEOUT_MINUTES: string(emergencyReplyTimeoutMinutes)
        EMERGENCY_FANOUT: string(emergencyFanout)
        EMERGENCY_HOLD_MINUTES: string(emergencyHoldMinutes)
        BRAND_NAME: brandName
      }
    )
    virtualNetworkSubnetId: serviceVirtualNetwork.?outputs.appSubnetID ?? ''
    // Authorization parameters
    authClientId: entraApp.outputs.applicationId
    authIdentifierUri: entraApp.outputs.identifierUri
    authExposedScopes: entraApp.outputs.exposedScopes
    authTenantId: tenant().tenantId
    delegatedPermissions: delegatedPermissions
    preAuthorizedClientIds: preAuthorizedClientIdsArray
    unauthenticatedClientAction: unauthenticatedClientAction
  }
  dependsOn: [keyVault] // the Key Vault reader role must exist before the app resolves its references
}

// Provider secrets, read by the Function App through Key Vault references
module keyVault 'app/keyvault.bicep' = {
  name: 'keyVault'
  scope: rg
  params: {
    name: keyVaultName
    location: location
    tags: tags
    environmentType: environmentType
    readerPrincipalId: apiUserAssignedIdentity.outputs.principalId
    officerPrincipalId: principalId // the postprovision hook creates a missing webhook secret
    officerPrincipalType: principalType
    secrets: {
      'sms-webhook-secret': smsWebhookSecret
      'twilio-auth-token': twilioAuthToken
    }
  }
}

// Entra ID application registration for MCP authentication (with predictable hostname)
module entraApp 'app/entra.bicep' = {
  name: 'entraApp'
  scope: rg
  params: {
    appUniqueName: '${functionAppName}-app'
    appDisplayName: 'MCP Authorization App (${functionAppName})'
    serviceManagementReference: serviceManagementReference
    functionAppHostname: '${functionAppName}.azurewebsites.net'
    preAuthorizedClientIds: preAuthorizedClientIdsArray
    managedIdentityClientId: apiUserAssignedIdentity.outputs.clientId
    managedIdentityPrincipalId: apiUserAssignedIdentity.outputs.principalId
    tags: tags
  }
}

// Backing storage for Azure functions backend API
module storage 'br/public:avm/res/storage/storage-account:0.8.3' = {
  name: 'storage'
  scope: rg
  params: {
    name: !empty(storageAccountName) ? storageAccountName : '${abbrs.storageStorageAccounts}${resourceToken}'
    allowBlobPublicAccess: false
    allowSharedKeyAccess: false // Disable local authentication methods as per policy
    dnsEndpointType: 'Standard'
    publicNetworkAccess: vnetEnabled ? 'Disabled' : 'Enabled'
    networkAcls: vnetEnabled ? {
      defaultAction: 'Deny'
      bypass: 'None'
    } : {
      defaultAction: 'Allow'
      bypass: 'AzureServices'
    }
    blobServices: {
      containers: [{name: deploymentStorageContainerName}]
    }
    minimumTlsVersion: 'TLS1_2'  // Enforcing TLS 1.2 for better security
    location: location
    tags: tags
  }
}

// Define the configuration object locally to pass to the modules
var storageEndpointConfig = {
  enableBlob: true  // Required for AzureWebJobsStorage, .zip deployment, Event Hubs trigger and Timer trigger checkpointing
  enableQueue: true  // Required for Durable Functions and MCP trigger
  enableTable: true  // Nexroza service-request store (Azure Table Storage)
  enableFiles: false   // Not required, used in legacy scenarios
  allowUserIdentityPrincipal: !isProd // the deployer may read and write data in dev only; prod data is reached through the app
}

// Consolidated Role Assignments
module rbac 'app/rbac.bicep' = {
  name: 'rbacAssignments'
  scope: rg
  params: {
    storageAccountName: storage.outputs.name
    appInsightsName: appInsights.outputs.name
    managedIdentityPrincipalId: apiUserAssignedIdentity.outputs.principalId
    userIdentityPrincipalId: principalId
    userIdentityPrincipalType: principalType
    enableBlob: storageEndpointConfig.enableBlob
    enableQueue: storageEndpointConfig.enableQueue
    enableTable: storageEndpointConfig.enableTable
    allowUserIdentityPrincipal: storageEndpointConfig.allowUserIdentityPrincipal
  }
}

// Virtual Network & private endpoint to blob storage
module serviceVirtualNetwork 'app/vnet.bicep' =  if (vnetEnabled) {
  name: 'serviceVirtualNetwork'
  scope: rg
  params: {
    location: location
    tags: tags
    vNetName: !empty(vNetName) ? vNetName : '${abbrs.networkVirtualNetworks}${resourceToken}'
  }
}

module storagePrivateEndpoint 'app/storage-PrivateEndpoint.bicep' = if (vnetEnabled) {
  name: 'servicePrivateEndpoint'
  scope: rg
  params: {
    location: location
    tags: tags
    virtualNetworkName: !empty(vNetName) ? vNetName : '${abbrs.networkVirtualNetworks}${resourceToken}'
    subnetName: serviceVirtualNetwork!.outputs.peSubnetName // the module only runs when vnetEnabled
    resourceName: storage.outputs.name
    enableBlob: storageEndpointConfig.enableBlob
    enableQueue: storageEndpointConfig.enableQueue
    enableTable: storageEndpointConfig.enableTable
  }
}

// Monitor application with Azure Monitor - Log Analytics and Application Insights
module logAnalytics 'br/public:avm/res/operational-insights/workspace:0.11.1' = {
  name: '${uniqueString(deployment().name, location)}-loganalytics'
  scope: rg
  params: {
    name: !empty(logAnalyticsName) ? logAnalyticsName : '${abbrs.operationalInsightsWorkspaces}${resourceToken}'
    location: location
    tags: tags
    dataRetention: isProd ? 90 : 30
    // The demo caps log ingestion at 1 GB a day (the module takes whole GB), far above its real volume.
    dailyQuotaGb: environmentType == 'demo' ? 1 : -1
  }
}

module appInsights 'br/public:avm/res/insights/component:0.6.0' = {
  name: '${uniqueString(deployment().name, location)}-appinsights'
  scope: rg
  params: {
    name: !empty(applicationInsightsName) ? applicationInsightsName : '${abbrs.insightsComponents}${resourceToken}'
    location: location
    tags: tags
    workspaceResourceId: logAnalytics.outputs.resourceId
    disableLocalAuth: true
  }
}

// Cost budget with email alerts (alerts only: the limits above are what cap spend)
module budget 'app/budget.bicep' = if (budgetMonthlyAmount > 0) {
  name: 'budget'
  scope: rg
  params: {
    name: 'budget-${environmentName}'
    amount: budgetMonthlyAmount
    contactEmails: !empty(alertEmail) ? [alertEmail] : []
  }
}

// Alert rules and the email action group (infra/monitoring.bicep), deployed with the app
module alerts 'monitoring.bicep' = if (!empty(alertEmail)) {
  name: 'alerts'
  scope: rg
  params: {
    alertEmail: alertEmail
    appInsightsName: appInsights.outputs.name
    environmentName: environmentName
    environmentType: environmentType
    location: location
    tags: tags
  }
}

// Microsoft Foundry account, project and model deployment for the agent
module foundry 'app/foundry.bicep' = if (foundryEnabled) {
  name: 'foundry'
  scope: rg
  params: {
    accountName: '${abbrs.cognitiveServicesAccounts}${resourceToken}'
    projectName: 'receptionist'
    location: foundryLocation
    tags: tags
    modelName: foundryModelName
    modelVersion: foundryModelVersion
    modelCapacity: foundryModelCapacity
    deployerPrincipalId: principalId
    deployerPrincipalType: principalType
    appPrincipalId: chatIdentity.outputs.principalId
  }
}

// Chat API (chat-api/): the browser's only backend. Identity first, so Redis and Foundry can grant it access.
module chatIdentity 'br/public:avm/res/managed-identity/user-assigned-identity:0.4.1' = {
  name: 'chatIdentity'
  scope: rg
  params: {
    location: location
    tags: tags
    name: '${abbrs.managedIdentityUserAssignedIdentities}chat-${resourceToken}'
  }
}

// Prod: Azure Managed Redis with Entra sign-in. Dev: a Redis sidecar inside the chat app (no extra resource).
module chatRedis 'app/redis.bicep' = if (isProd) {
  name: 'chatRedis'
  scope: rg
  params: {
    name: '${abbrs.cacheRedis}${resourceToken}'
    location: location
    tags: tags
    dataOwnerObjectId: chatIdentity.outputs.principalId
  }
}

module chat 'app/chat.bicep' = {
  name: 'chat'
  scope: rg
  params: {
    location: location
    tags: tags
    environmentType: environmentType
    environmentName: '${abbrs.appManagedEnvironments}${resourceToken}'
    appName: '${abbrs.appContainerApps}chat-${resourceToken}'
    identityId: chatIdentity.outputs.resourceId
    identityClientId: chatIdentity.outputs.clientId
    identityPrincipalId: chatIdentity.outputs.principalId
    logAnalyticsWorkspaceId: logAnalytics.outputs.resourceId
    imageName: chatImageName
    foundryProjectEndpoint: foundry.?outputs.projectEndpoint ?? existingFoundryProjectEndpoint
    agentName: 'Plumbing-Service-Coordinator'
    allowedOrigins: chatAllowedOrigins
    dailyTurnLimit: chatDailyTurnLimit
    managedRedisUrl: chatRedis.?outputs.url ?? ''
  }
}

// App outputs
output APPLICATIONINSIGHTS_CONNECTION_STRING string = appInsights.outputs.connectionString
output AZURE_LOCATION string = location
output AZURE_RESOURCE_GROUP string = rg.name
output AZURE_ENV_TYPE string = environmentType
output AZURE_KEY_VAULT_NAME string = keyVault.outputs.name
output AZURE_TENANT_ID string = tenant().tenantId
output SERVICE_API_NAME string = api.outputs.SERVICE_API_NAME
output SERVICE_API_DEFAULT_HOSTNAME string = api.outputs.SERVICE_MCP_DEFAULT_HOSTNAME
output AZURE_FUNCTION_NAME string = api.outputs.SERVICE_API_NAME

// Entra App outputs
output ENTRA_APPLICATION_ID string = entraApp.outputs.applicationId
output ENTRA_APPLICATION_OBJECT_ID string = entraApp.outputs.applicationObjectId
output ENTRA_SERVICE_PRINCIPAL_ID string = entraApp.outputs.servicePrincipalId
output ENTRA_IDENTIFIER_URI string = entraApp.outputs.identifierUri

// Authorization outputs
output AUTH_ENABLED bool = api.outputs.AUTH_ENABLED
output CONFIGURED_SCOPES string = api.outputs.CONFIGURED_SCOPES

// Pre-authorized applications
output PRE_AUTHORIZED_CLIENT_IDS string = preAuthorizedClientIds

// Entra App redirect URI outputs
output CONFIGURED_REDIRECT_URIS array = entraApp.outputs.configuredRedirectUris
output AUTH_REDIRECT_URI string = entraApp.outputs.authRedirectUri

// Foundry outputs (read by the azd postdeploy hook; empty when foundryEnabled is false)
// Chat API
output SERVICE_CHAT_NAME string = chat.outputs.appName
output SERVICE_CHAT_URL string = chat.outputs.url
output CHAT_IDENTITY_PRINCIPAL_ID string = chatIdentity.outputs.principalId

output FOUNDRY_ACCOUNT_NAME string = foundry.?outputs.accountName ?? ''
output FOUNDRY_PROJECT_NAME string = foundry.?outputs.projectName ?? ''
output FOUNDRY_PROJECT_ENDPOINT string = foundry.?outputs.projectEndpoint ?? ''
output FOUNDRY_MODEL_DEPLOYMENT string = foundry.?outputs.modelDeploymentName ?? ''
