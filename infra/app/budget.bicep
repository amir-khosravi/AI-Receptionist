// Monthly cost budget for the environment's resource group, with email alerts.
//
// Azure budgets alert; they do not stop resources. Spend is capped by the template itself
// (scale to zero, one replica, a daily cap on agent turns, a log ingestion cap, a small model
// quota); the budget tells you if that ever stops being true.

@description('Budget name')
param name string

@description('Monthly amount in the billing currency of the subscription')
@minValue(1)
param amount int

@description('First day of the current month (budgets must start on the 1st and not in the past)')
param startDate string = utcNow('yyyy-MM-01')

@description('Extra addresses to notify; subscription Owners and Contributors are always notified')
param contactEmails array = []

var contactRoles = ['Owner', 'Contributor']

resource budget 'Microsoft.Consumption/budgets@2024-08-01' = {
  name: name
  properties: {
    category: 'Cost'
    amount: amount
    timeGrain: 'Monthly'
    timePeriod: {
      startDate: startDate
    }
    notifications: {
      actual50: {
        enabled: true
        operator: 'GreaterThanOrEqualTo'
        threshold: 50
        thresholdType: 'Actual'
        contactEmails: contactEmails
        contactRoles: contactRoles
      }
      actual90: {
        enabled: true
        operator: 'GreaterThanOrEqualTo'
        threshold: 90
        thresholdType: 'Actual'
        contactEmails: contactEmails
        contactRoles: contactRoles
      }
      forecast100: {
        enabled: true
        operator: 'GreaterThanOrEqualTo'
        threshold: 100
        thresholdType: 'Forecasted'
        contactEmails: contactEmails
        contactRoles: contactRoles
      }
    }
  }
}
