# What must exist in the SAP tenant

The MCP server only talks to two endpoints. Both are built in the private repo **Yoga56/ai-sap-gateway** (abapGit, ABAP Cloud, released objects only) and set up in ADT and Fiori.

| Part | Name in the project | Used for |
|---|---|---|
| OData V4 service (read) | service binding `ZAI_SB_LOGISTICS_READ`, definition `ZAI_SD_LOGISTICS_READ` | `sap_read`, `sap_count`; `service_url` in `config.json` |
| HTTP service (write) | `ZAI_HTTP_TX`, handler `ZCL_AI_TX_HANDLER` | `sap_validate`, `sap_create`; `write.service_url` |
| Configuration table | `ZAI_CFG` (filled by `ZCL_AI_CFG_SEED`) | allowed fields and limits per action |
| Request log | `ZAI_REQLOG` | who asked for what (the SAP creator shows the gateway user) |

## Setup in the tenant (summary)
1. Pull the SAP repo into your ABAP Cloud project with abapGit and activate everything.
2. Run `ZCL_AI_CFG_SEED` (F9) and edit the `LIMIT` rows for your plant, organization, group and currency.
3. Publish the OData service binding; publish the HTTP service.
4. Fiori: create a **Communication User**, a **Communication System** for the gateway client, and **Communication Arrangements** for the read scenario and the write scenario `ZAI_SC_LOGISTICS_WRITE`.
5. Authorizations of the user come from the scenario. Purchase requisition write: `M_BANF_BSA`, `M_BANF_EKG`, `M_BANF_EKO`, `M_BANF_WRK`. Purchase order write: `M_BEST_BSA`, `M_BEST_EKG`, `M_BEST_EKO`, `M_BEST_WRK`. Each with ACTVT 01, 02, 03 and the plant, organization and group values you allow (include the blank value). Goods receipt is covered by the material document authorizations of the scenario. Re-save the arrangement after changing the scenario.
6. Health check: a GET on the write `service_url` returns `{"Status":"OK"}`.

Details and the reasons behind each step are in the SAP repo (`docs/STEP_1C_ADT.md`, `docs/TRANSACTION_SUPPORT.md`).

## Clearing and journal entry post (SOAP, no ABAP)
These two actions call SAP-delivered SOAP services. In Fiori create a communication arrangement for scenario **SAP_COM_0002 (Finance - Posting Integration)** with the same communication system and user, then set `write.soap_base_url` (`https://<tenant>-api.s4hana.cloud.sap/sap/bc/srt/scs_ext/sap`), the two `endpoint` values, `chart_of_accounts` and the limits in `server/config.json`. Reading cleared items back uses the read entity `VendorAccountingItem`.

## Outbound delivery (OData, no ABAP)
`dlv`, `pgi` and `rgi` call the hub API Outbound Delivery (A2X), `API_OUTBOUND_DELIVERY_SRV;v=0002`. Create a communication arrangement for scenario **SAP_COM_0106 (Delivery Processing Integration)** with the same communication system and user, and set `write.odata_base_url` (`https://<tenant>-api.s4hana.cloud.sap/sap/opu/odata/sap`) in `server/config.json`. The sales order check before `dlv` uses the read entity `SalesOrderItem`. The request body follows the hub reference and is unverified in a tenant.

## Reading from other SAP APIs (hub APIs)
An entity in `entities` can point at another service: add `service_url` (full URL of the service, from the communication arrangement), `entity_set` (the set name) and, for OData V2, `"v2": true`. Example: `OutboundDelivery` and `OutboundDeliveryItem` in `config.example.json`. Cost center, project / WBS and billing document are hub OData V4 APIs: add them the same way once you have their service URL. Count is not available for V2 entities.

## Credit block (SAP_COM_0325)
`crcheck` and `crrelease` call `API_SLS_DOC_WITH_CREDIT_BLOCK` (OData V2). Create a communication arrangement for scenario **SAP_COM_0325 (Sales Credit Management Integration)** with the same communication system and user. Add the read entity `CreditBlockedSalesDocument` (see `config.example.json`) and set the release limits `sales_organizations` and `max_amount` in the action config. Not run in a tenant yet.
