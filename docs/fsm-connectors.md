# Field service connectors

Set `VOICE2TICKET_FSM_CONFIG` to the path of a server-side JSON file to select one or more ticket systems. Leaving this setting unset preserves the existing Jira and sample-ticket selection. These integrations have automated tests using synthetic API responses. Live account acceptance testing is pending for all six providers.

## Configure a sandbox

The following example connects a ServiceNow instance and a Simpro company. Replace the origins, account identifiers and native record IDs with sandbox values. Each account identifier identifies the real tenant to which the credentials belong. The file can live outside the checkout.

```json
{
  "providers": {
    "servicenow": {
      "account": "field-service-dev",
      "base_url": "https://YOUR-INSTANCE.service-now.com",
      "sites": {
        "Indiranagar": {"location": "YOUR_LOCATION_SYS_ID"}
      }
    },
    "simpro": {
      "account": "simpro-sandbox-company-0",
      "base_url": "https://YOUR-BUILD.simprosuite.com/api/v1.0/companies/0",
      "sites": {
        "Whitefield": {"Type": "Service", "Customer": 100, "Site": 200}
      }
    }
  }
}
```

Each provider can search and file approved reports on existing jobs without a `sites` section. To enable creation, map each spoken site to exactly one provider and supply its native create fields. The assistant receives the destination and site defaults during read-back. Use site defaults only for details the business has already established for that site. Providers requiring a different appointment, service item or customer on every job need a corresponding site profile or an extension to the creation conversation.

The app searches the configured systems concurrently. Each returns up to three open candidates. Keys include the source, so a job numbered 123 in two systems requires a spoken selection. A source error fails the search rather than presenting a partial match as unique. All later reads and writes use the selected source. Existing visits are bound to their connector configuration. Start a new visit after changing that configuration.

### Provider setup

| Provider key | Base URL or version | Native records, access and creation fields |
| --- | --- | --- |
| `servicenow` | Your HTTPS instance origin | Table API reads and creates `wm_order`, reads `sys_journal_field` for work notes and appends to `work_notes`. Grant the integration user the corresponding table, field and row ACLs. Supply mandatory instance-specific fields such as location or account in the site profile. [ServiceNow Table API](https://www.servicenow.com/docs/r/api-reference/rest-apis/c_TableAPI.html) |
| `salesforce` | `https://YOUR-DOMAIN.my.salesforce.com/services/data/vXX.X` with a supported numeric version | WorkOrder, WorkOrderFeed and internal FeedItem text posts. Enable work-order feed tracking and grant API access, field read access, work-order create and feed-post access. Site defaults can include `AccountId`, `Street` and `City`. [Salesforce work-order reference](https://developer.salesforce.com/docs/platform/field-reference/references/field-reference/salesforce-field-reference-workorder.html) |
| `servicetitan` | `https://api-integration.servicetitan.io/jpm/v2/tenant/YOUR_TENANT_ID` | Job Planning and Management jobs and job notes. Set `SERVICETITAN_APP_KEY` in addition to OAuth. Grant the app job and note read/write access. Creation needs `customerId`, `locationId`, `businessUnitId`, `jobTypeId`, `priority`, `campaignId` and `appointments`. Supply valid appointment data for each sandbox booking. Spoken site names can match the configured location ID. [ServiceTitan JPM schema](https://developer.servicetitan.io/api/docs/apis/tenant-jpm-v2) |
| `jobber` | Fixed Jobber GraphQL endpoint. Set `api_version` in the JSON to an active version approved for the app | Jobs and job notes. Configure job read/write and related property/note access. Use a creation profile with the client and property IDs and any job settings required by the connected schema. Verify mutations in the account's GraphiQL before enabling writes. [Jobber API](https://developer.getjobber.com/docs/using_jobbers_api/api_queries_and_mutations/) |
| `simpro` | Build origin plus `/api/v1.0/companies/COMPANY_ID` | Company jobs and job notes. Grant access to the company and these resources. Creation requires a job `Type`, `Site` and the relevant customer or customer contract. [Simpro jobs and notes](https://developer.simprogroup.com/apidoc/?page=12ceff2290bb9039beaa8f36d5dec226) |
| `zoho` | Your regional FSM API URL, e.g. `https://fsm.zoho.com/fsm/v1` | Work_Orders and related Notes. Grant work-order read/create scopes and the user's corresponding work-order and note permissions. Creation needs the correct Type, customer, service and billing address IDs, service line items and territory where applicable. [Zoho creation fields](https://www.zoho.com/fsm/developer/help/api/create-work-order.html) · [Zoho notes](https://www.zoho.com/fsm/developer/help/api/create-note.html) |
| `jira` | Uses the existing `JIRA_*` environment variables | Include `"jira": {"sites": {"Jira demo site": {}}}` to search Jira alongside the other providers. Jira retains its existing report edit, work-order creation and status transitions. |

### Credentials

Prefix environment variables with the uppercase provider key. For example, `SIMPRO_ACCESS_TOKEN` supplies a bearer token. `SIMPRO_ACCESS_TOKEN_FILE` reads the current access token from a mounted secret on each request. Zoho uses the Zoho OAuth header and Jobber sends its configured API version.

For integrations supporting OAuth client credentials, set the provider's `token_url` in the JSON and provide `<PROVIDER>_CLIENT_ID` and `<PROVIDER>_CLIENT_SECRET`. Tokens are cached until shortly before expiry. ServiceTitan's integration issuer is `https://auth-integration.servicetitan.io/connect/token`. Zoho uses its regional accounts token URL and also needs `ZOHO_REFRESH_TOKEN`. Jobber uses the authorization-code grant and rotating refresh tokens. Supply a current Jobber access token or point `JOBBER_ACCESS_TOKEN_FILE` at an atomically rotated secret managed by your OAuth integration.

### Verify

```powershell
$env:VOICE2TICKET_FSM_CONFIG = 'C:\path\to\fsm-sandbox.json'
.\.venv\Scripts\python.exe scripts/smoke_fsm.py --number 123
.\.venv\Scripts\python.exe -m uvicorn voice2ticket.api:app --env-file .env
```

The smoke command reads jobs and notes. For a Jobber match it also validates the report mutation against the connected schema with its write field skipped. To exercise a write, use a sandbox job and the app's spoken read-back flow. Check the native note for work done, parts, hours, outcome, follow-up and the approval quote. For these six adapters, filing a report appends a note. Scheduling, inventory, billing, work logs and native status transitions are separate provider workflows. Some providers scan result pages for free-text clues. An incomplete scan returns an error once the pagination limit is reached.

A pending submission is checkpointed before the native write in hosted visits. If the provider response is lost, retrying the same approval looks for the operation marker in that job's history before reporting success. An unconfirmed write stays pending for reconciliation. Hosted session persistence requires the same direct PostgreSQL connection setting as the Jira app.
