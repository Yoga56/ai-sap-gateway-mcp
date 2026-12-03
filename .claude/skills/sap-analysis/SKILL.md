---
name: sap-analysis
description: Deep analysis of SAP data through the sap-logistics MCP server, delivered as a report with charts. Use when the user asks to analyze, find anomalies, trends, top suppliers or customers, ageing, blocked or open documents, or asks for a graph, chart, dashboard or report of SAP data.
model: sonnet
---

# SAP deep analysis

Read-only: use `sap_list_entities`, `sap_read`, `sap_count`. Never call `sap_create` in an analysis; propose actions and let the user decide.

## Steps
1. Agree the question and the period if unclear. `sap_list_entities` shows the entities and their row caps.
2. Size first with `sap_count` (not available for hub APIs). Select only the fields you need.
3. Read every row of the scope with `sap_read` and `save=true`: all pages go to one JSON file in `reports/data/`. If the answer still has `next_skip`, the report must say what was not read.
4. Compute totals, medians and rankings with a script that loads those files. Never retype rows.
5. Write the findings and charts as a report (below), then give the user a short summary and the file path.

## Orchestration
You (the capable model) plan and judge; the `sap-reader` agent (smaller model) fetches and counts.
1. Write the plan first: at most 6 independent tasks, each with entity, filter, fields, period and the exact numbers to return. Show it to the user in a few lines.
2. Give each task to a `sap-reader` agent, independent ones in parallel. The agent sees only your task text.
3. Check the results against each other. Re-read yourself any finding you will report as important, and send a task back once if it is incomplete.
4. A small question (one or two reads) needs no agents: do it yourself.

## SAP limits and traps
- `$filter` on amount or quantity fields is rejected; `orderby` on them works.
- Never add amounts across currencies or quantities across units: group by them.
- A price may be per 100 or 1000: read the price quantity before comparing unit prices.
- Use `status_meanings` for status codes. Do not guess codes or field names it or the rows do not show.
- A large or odd value is a lead, not a fault. Say it needs checking, and whether the data looks like test data.

## Realized profit
Entity `ProfitAndLossLine`: posted P&L amounts per account, customer, product and sales document, in company code currency. Filter one `Ledger` (ask which is leading, often `0L`) and `FiscalYear`. Income posts as credit (negative) and expense as debit (positive), so profit is minus the sum of `Amount`. Manufacturing or clearing accounts may need to be left out for a gross margin: show the accounts used and ask.

## Report
Write a spec JSON and run `python3 .claude/skills/sap-analysis/report.py spec.json reports/<name>.html`:

```json
{"title": "Open purchase orders 2026", "note": "Scope, period, rows read, what was not read",
 "sections": [{"heading": "Net value by supplier (IDR)", "text": "One sentence with the finding.",
               "chart": "bar", "data": [["1000090", 125000000], ["EGW001", 90000000]],
               "table": [["PurchaseOrder", "Net value"], ["4500000427", "20000000"]]}]}
```

`data` (non-negative numbers, one unit per chart) and `table` are optional. Pick `chart` by the question:

| chart | Use for |
|---|---|
| `bar` (default) | ranking, such as top suppliers or customers |
| `column` | a few periods or categories side by side, up to about 12 |
| `line` | a trend over time, points in time order |
| `pie` | shares of one total, up to 8 slices (group the rest as Other) |

Charts are drawn locally. Never send SAP data to an online chart service.

The report holds company data: keep it in `reports/` (git ignored). Do not commit, publish or send it unless the user asks.
