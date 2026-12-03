---
name: sap-analysis
description: Deep analysis of SAP data through the sap-logistics MCP server, delivered as a report with charts. Use when the user asks to analyze, find anomalies, trends, top suppliers or customers, ageing, blocked or open documents, or asks for a graph, chart, dashboard or report of SAP data.
---

# SAP deep analysis

Read-only: use `sap_list_entities`, `sap_read`, `sap_count`. Never call `sap_create` in an analysis; propose actions and let the user decide.

## Steps
1. Agree the question and the period if unclear. `sap_list_entities` shows the entities and their row caps.
2. Size first with `sap_count` (not available for hub APIs). Select only the fields you need.
3. Read every row of the scope: when `has_more` is true, read again ordered by the key with a filter `Key gt '<last key>'` (for items, page header by header or by date ranges). If you stop early, the report must say what was not read.
4. Compute totals, medians and rankings with a script on the rows, not by eye.
5. Write the findings and charts as a report (below), then give the user a short summary and the file path.

## SAP limits and traps
- `$filter` on amount or quantity fields is rejected; `orderby` on them works.
- Never add amounts across currencies or quantities across units: group by them.
- A price may be per 100 or 1000: read the price quantity before comparing unit prices.
- Use `status_meanings` for status codes. Do not guess codes or field names it or the rows do not show.
- A large or odd value is a lead, not a fault. Say it needs checking, and whether the data looks like test data.

## Report
Write a spec JSON and run `python3 .claude/skills/sap-analysis/report.py spec.json reports/<name>.html`:

```json
{"title": "Open purchase orders 2026", "note": "Scope, period, rows read, what was not read",
 "sections": [{"heading": "Net value by supplier (IDR)", "text": "One sentence with the finding.",
               "bars": [["1000090", 125000000], ["EGW001", 90000000]],
               "table": [["PurchaseOrder", "Net value"], ["4500000427", "20000000"]]}]}
```

`bars` (non-negative numbers, one unit per chart) and `table` are optional. For months, give the bars in time order.

The report holds company data: keep it in `reports/` (git ignored). Do not commit, publish or send it unless the user asks.
