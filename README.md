# ai-sap-gateway-mcp

MCP server that lets an AI client (Claude Code, Claude Desktop, any MCP client) work with SAP S/4HANA Cloud Public Edition through a **Communication User**:

| Tool | What it does |
|---|---|
| `sap_list_entities`, `sap_read`, `sap_count` | Read-only queries on released logistics data (purchase orders, requisitions, sales orders, material documents, stock, invoices, ...). The entity list, key fields and row limits come from `server/config.json`. |
| `sap_validate(action, items, header)` | Dry run of a write (`pr` purchase requisition, `po` purchase order, `gm` goods movement, `cancel`). Nothing is created. |
| `sap_clear_check(items, header)` | Read-only: are the items of a clearing request cleared now? |
| `sap_create(action, items, header)` | Creates the real document, only after a passing validate of the same data within 10 minutes. The client must ask you to confirm. |

The SAP side (OData read service, HTTP write handler, communication scenarios, authorizations) is in the private repo **Yoga56/ai-sap-gateway**. This repo is only the MCP server. Read [docs/SAP_SIDE.md](docs/SAP_SIDE.md) first to see what must exist in the tenant.

An AI agent can do most of the install itself: see [AGENTS.md](AGENTS.md).

## What it can do

### Read (14 entities, read-only)
| Area | Entities | Example questions |
|---|---|---|
| Purchasing | `PurchaseOrderHeader`, `PurchaseOrderItem`, `PurchaseOrderHistory`, `PurchaseOrderChangeDocument`, `PurchaseRequisitionItem` | "open POs for supplier X", "what was received and invoiced on PO Y", "who changed this PO" |
| Sales | `SalesOrderHeader`, `SalesOrderItem`, `SalesDocumentFlow` | "sales orders created this week", "follow-on documents of order Z" |
| Inventory | `MaterialDocumentItem`, `MaterialStock` | "stock of material M in plant P", "goods movements on a PO" |
| Finance | `SupplierInvoiceHeader`, `SupplierInvoiceItem`, `VendorAccountingItem` | "invoices of supplier X", "open vendor items" |
| Master data | `FactoryCalendar` | "is this date a working day" |

Tools: `sap_list_entities` (what exists and its keys), `sap_read` (filter, select, order by, top; capped per entity), `sap_count`. Fields can be masked in the config (`mask_fields`). You can add or remove entities in `server/config.json`; the SAP service must expose them.

### Write (3 actions, validate then create)
| Action | Creates | Header fields | Item fields |
|---|---|---|---|
| `pr` | Purchase requisition | `Type`, `Description` | `Plant`, `Text`, `Material`, `MaterialGroup`, `Quantity`, `BaseUnit`, `Price`, `Currency`, `PurchasingGroup`, `PurchasingOrganization`, `AccountAssignmentCategory`, `DeliveryDate`; sub-items `CostCenter`, `GlAccount`, `Quantity`, `BaseUnit` |
| `po` | Purchase order | `Type`, `Supplier`, `CompanyCode`, `PurchasingOrganization`, `PurchasingGroup`, `Currency` | `Text`, `Material`, `MaterialGroup`, `Plant`, `Quantity`, `BaseUnit`, `Price`, `PriceUnitQuantity`, `Currency`, `AccountAssignmentCategory`, `PurchaseRequisition`, `PurchaseRequisitionItem` (a PO can point at a PR) |
| `so` | Sales order (create; price from SAP pricing) | `Type`, `SalesOrganization`, `DistributionChannel`, `Division`, `SoldToParty`, `CustomerReference`, `RequestedDeliveryDate` | `Material`, `Quantity`, `Unit`, `Plant`, `StorageLocation`, `Text` |
| `dlv` | Create an outbound delivery from sales order items (OData API; SAP checks stock and blocks when sent) | `ShippingPoint` | `SalesOrder`, `SalesOrderItem`, `Quantity`, `Unit` |
| `crcheck` | Repeat the credit check of a blocked sales document (removes the block if it passes) | `SalesDocument` | none |
| `crrelease` | Release the credit block (overrides the credit control; config limits sales organization and amount) | `SalesDocument` | none |
| `pgi` | Post goods issue of a delivery | `DeliveryDocument` | none |
| `rgi` | Reverse goods issue of a delivery | `DeliveryDocument` | none |
| `si` | Supplier invoice. Validate is SAP's own simulation. Items with `PurchaseOrder` refer to a PO, others are G/L lines | `IsCreditMemo`, `CompanyCode`, `DocumentDate`, `PostingDate`, `SupplierInvoiceReference`, `Supplier`, `Currency`, `GrossAmount`, `PaymentTerms`, `TaxAutomatic`, `Status` | `PurchaseOrder`, `PurchaseOrderItem`, `Amount`, `Quantity`, `Unit`, `TaxCode`, `GLAccount`, `DebitCreditCode`, `CostCenter`, ... |
| `sipost`, `sirelease`, `sidelete`, `sicancel` | Post a parked invoice, release for payment, delete a parked invoice, cancel (reverse). Only invoices created by the gateway | `SupplierInvoice`, `FiscalYear` (`sicancel` also `ReversalReason`, `PostingDate`) | none |
| `bill` | Create billing documents from delivery, sales order or billing request numbers | `DisablePostingToAccounting`, `CutOffBillingDate` | `SDDocument` |
| `billpost` | Post a billing document to accounting | `BillingDocument` | none |
| `pochg`, `sochg` | Change a PO or sales order created by the gateway (only the fields you send) | `PurchaseOrder` / `SalesOrder` and header fields | `PurchaseOrderItem` / `SalesOrderItem` and item fields (optional) |
| `gm` | Goods movement: goods receipt for a PO (101), goods issue (201, 261), scrap (551), transfer (311, 301), receipt without PO (501). Allowed types are set in `ZAI_CFG`. Needs the newer SAP handler for types other than 101. | `MovementCode` (01 receipt for PO, 03 issue, 04 transfer, 05 other receipt), `PostingDate`, `DocumentDate`, `Text` | `MovementType`, `RefDocType`, `PurchaseOrder`, `PurchaseOrderItem`, `Material`, `Plant`, `StorageLocation`, `Quantity`, `BaseUnit`, `IssuingOrReceivingPlant`, `CostCenter`, `GlAccount`, `ManufacturingOrder`, `ManufacturingOrderItem` |
| `cancel` | Cancel (reverse) a material document created through the gateway. No items. Needs the newer SAP handler. | `MaterialDocument`, `MaterialDocumentYear`, `PostingDate` (open period) | none |
| `clear` | Clear open supplier, customer and G/L items (open item clearing) through SAP's SOAP service. Asynchronous: after sending, the gateway reads the items until they show as cleared. `sap_clear_check` re-checks later. | `CompanyCode`, `AccountingDocumentType`, `DocumentDate`, `PostingDate`, `CurrencyCode`, `DocumentHeaderText`, `ReferenceDocument` | `AccountType`, `APARAccount`, `FiscalYear`, `AccountingDocument`, `AccountingDocumentItem` (`AccountType` K or D; G/L items have `GLAccount` instead of `AccountType`/`APARAccount`) |
| `je` | Post a journal entry (G/L, supplier, customer and tax lines) through SAP's SOAP service. Must balance; returns the document number. | `CompanyCode`, `AccountingDocumentType`, `DocumentDate`, `PostingDate`, `DocumentHeaderText`, `Reference1InDocumentHeader`, `ReversalReason`, `ReversalDate` | `GLAccount` (optional `TaxCode`), `Creditor`, `Debtor`, or a tax line (`TaxCode`, `TaxBaseAmount`, `Amount`); `Amount`, `Currency`, `DebitCreditCode` (S debit, H credit), `DocumentItemText`, `AssignmentReference` |
| `reverseje` | Reverse a journal entry posted through the gateway. No items. Needs the newer SAP handler. | `CompanyCode`, `FiscalYear`, `AccountingDocument`, `PostingDate`, `ReversalReason` | none |

How a write behaves:
- `sap_validate` is a dry run: SAP checks the data and nothing is kept. `sap_create` only works after a passing validate of the same data (within 10 minutes).
- Every result carries a briefing for the user: what will be or was created, what to be aware of, what to check afterwards. The AI must show it and ask before `sap_create`.
- Allowed fields and limits (document type, plant, organization, group, currency, maximum items and amount) are set in the SAP table `ZAI_CFG`, not in this repo. Anything not listed is refused.
- SAP messages come back with class, number and variables (for example `M7 053`). Failed saves create nothing.
- Supplier, PR and item numbers may be sent without leading zeros; units as `PC`, dates as `2026-11-30`.

### Not supported
Delete of POs and sales orders, cancelling or changing documents not created through the gateway, billing cancel, change of supplier invoices, PO delivery dates, cost center / project / WBS / production order create and change, approvals and releases of POs and PRs (SAP offers no action). See `docs/TRANSACTION_SUPPORT.md` in the SAP repo for the plan.

## Install, step by step

You need: Python 3.10+, an SAP tenant with the SAP side set up, and the communication user and password.

1. **Get the code**
   ```bash
   git clone https://github.com/Yoga56/ai-sap-gateway-mcp.git
   cd ai-sap-gateway-mcp
   ```
2. **Create a virtual environment and install**
   ```bash
   python3 -m venv .venv
   .venv/bin/pip install -r server/requirements.txt
   ```
3. **Run the tests** (they use a fake SAP, no connection needed)
   ```bash
   cd server
   ../.venv/bin/python -m pytest -q   # run from inside server/
   cd ..
   ```
4. **Create your config.** Copy the example and put your tenant host in both `service_url` values (`<tenant>` is the part before `-api.s4hana.cloud.sap`):
   ```bash
   cp server/config.example.json server/config.json
   ```
   `server/config.json` is git-ignored. Remove the whole `write` block to run read-only. Add or remove entities in `entities`; the AI can only read what is listed.
5. **Store the password** (never in a file). On macOS, in your own terminal (it prompts):
   ```bash
   security add-generic-password -a "$USER" -s ai-sap-gateway -w
   ```
   On other systems set `SAP_COMM_PASSWORD` in the environment that starts the MCP client. A separate write user is optional: `SAP_WRITE_USER` and `SAP_WRITE_PASSWORD` (default: same as read).
6. **Smoke test against SAP** (reads one row of every entity, prints only field names and counts):
   ```bash
   SAP_COMM_USER=YOUR_USER SAP_COMM_PASSWORD=... .venv/bin/python server/smoke.py server/config.json
   ```
7. **Register the server in your client**
   - Claude Code, one command (use your absolute path and user):
     ```bash
     claude mcp add sap-logistics -e SAP_COMM_USER=YOUR_USER -- /ABSOLUTE/PATH/ai-sap-gateway-mcp/server/run.sh
     ```
     or copy `.mcp.json.example` to `.mcp.json` in the project you start Claude Code from and fix the path. Project servers are read from the folder the session starts in, and the first use asks you to approve the server.
   - Claude Desktop: add the same `command` and `env` under `mcpServers` in its config file.
8. **Restart the client** and ask: "list the SAP entities". Then try a read ("count purchase orders"), then a write validate.

## Writing safely

- `sap_validate` first, always. It does not create anything. Some rules (closed posting period, missing storage location) only fail at save; then `sap_create` returns the SAP message (class, number, variables) and nothing is posted.
- Send external values: units as `PC`, dates as `2026-11-30`, numbers like supplier `1000042` (the server pads ALPHA fields). Goods movements: PostingDate in an open period; StorageLocation when the PO item has none (ask the user which one; do not guess).
- Created documents are real. The AI cannot change, cancel or delete them. The result tells the AI what to brief you on. `docs/` in the SAP repo lists what is supported.
- Config changes (limits, allowed fields) for the SAP handler live in the SAP table `ZAI_CFG`, not here.

## Files

- `server/sap_mcp.py` tools and read client, `server/sap_write.py` validate-then-create gate and briefing
- `server/config.example.json` entities, write actions, field maps, briefing texts
- `server/run.sh` starts the server (credentials from environment or Keychain)
- `server/test_*.py`, `server/smoke.py` tests and live check

## Troubleshooting

- `401`: wrong user or password, or the communication arrangement is not active.
- `403` / "missing authorizations": the scenario lacks authorization objects; see `docs/SAP_SIDE.md`.
- `SAP returned 500` with an empty body on a write: the handler is older than the fix for failed saves; update `ZCL_AI_TX_HANDLER` in the SAP repo.
- The tools do not show up: the client started in another folder, or you did not approve the project server, or the venv is missing (step 2).

## Analysis skill
`.claude/skills/sap-analysis` makes Claude Code do a read-only deep analysis and write an HTML report with bar, column, line and pie charts to `reports/` (git ignored). Open Claude Code in this folder and ask, for example, "analyze 2026 purchase orders and make a graph".
