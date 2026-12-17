// Microsoft Foundry: the AI Services account, one project and the model deployment the agent uses.
//
// What is NOT here, and why:
// - The MCP project connection: it stores the Function App's mcp_extension system key, which
//   only exists after the code is deployed and the MCP extension has started. The azd
//   postdeploy hook (scripts/hooks/postdeploy.py) creates or rotates it.
// - The agent itself: agent versions are data-plane objects, not ARM resources. The same hook
//   publishes a new version from agent/instructions.md.

param accountName string
param projectName string
param location string
param tags object = {}

@description('Model deployment the agent runs on. The deployment name is the model name.')
param modelName string
param modelVersion string

@description('Thousands of tokens per minute for the GlobalStandard deployment')
param modelCapacity int

@description('Principal that publishes agent versions (the deployer: a person locally, the CI service principal in GitHub)')
param deployerPrincipalId string = ''

@allowed(['User', 'ServicePrincipal', 'Group'])
param deployerPrincipalType string = 'User'

@description('Principal id of the chat API identity: gets Azure AI User to call the agent. Empty skips it.')
param appPrincipalId string = ''

// Azure AI User: data-plane access to build and run agents in the project, no control-plane rights.
var azureAiUser = '53ca6127-db72-4b80-b1b0-d745d6d5456d'

resource account 'Microsoft.CognitiveServices/accounts@2025-06-01' = {
  name: accountName
  location: location
  tags: tags
  kind: 'AIServices'
  sku: {
    name: 'S0'
  }
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    allowProjectManagement: true
    customSubDomainName: accountName
    // Entra ID only: no account keys to leak or rotate.
    disableLocalAuth: true
    publicNetworkAccess: 'Enabled'
  }
}

resource project 'Microsoft.CognitiveServices/accounts/projects@2025-06-01' = {
  parent: account
  name: projectName
  location: location
  tags: tags
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    displayName: 'AI Receptionist'
    description: 'Customer-facing receptionist agent; acts only through the MCP tools on the Function App.'
  }
}

resource model 'Microsoft.CognitiveServices/accounts/deployments@2025-06-01' = {
  parent: account
  name: modelName
  sku: {
    name: 'GlobalStandard'
    capacity: modelCapacity
  }
  properties: {
    model: {
      format: 'OpenAI'
      name: modelName
      version: modelVersion
    }
    versionUpgradeOption: 'NoAutoUpgrade'
  }
}

resource deployerRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (!empty(deployerPrincipalId)) {
  name: guid(account.id, deployerPrincipalId, azureAiUser)
  scope: account
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', azureAiUser)
    principalId: deployerPrincipalId
    principalType: deployerPrincipalType
  }
}

resource appRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (!empty(appPrincipalId)) {
  name: guid(account.id, appPrincipalId, azureAiUser)
  scope: account
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', azureAiUser)
    principalId: appPrincipalId
    principalType: 'ServicePrincipal'
  }
}

output accountName string = account.name
output projectName string = project.name
output projectEndpoint string = 'https://${account.properties.customSubDomainName}.services.ai.azure.com/api/projects/${project.name}'
output modelDeploymentName string = model.name
