# ai-sap-gateway-mcp

MCP server that lets an AI client (Claude Code, Claude Desktop, any MCP client) work with SAP S/4HANA Cloud Public Edition through a **Communication User**:

| Tool | What it does |
|---|---|
| `sap_list_entities`, `sap_read`, `sap_count` | Read-only queries on released logistics data (purchase orders, requisitions, sales orders, material documents, stock, invoices, ...). The entity list, key fields and row limits come from `server/config.json`. |
| `sap_validate(action, items, header)` | Dry run of a write (`pr` purchase requisition, `po` purchase order, `gr` goods receipt). Nothing is created. |
| `sap_create(action, items, header)` | Creates the real document, only after a passing validate of the same data within 10 minutes. The client must ask you to confirm. |

The SAP side (OData read service, HTTP write handler, communication scenarios, authorizations) is in the private repo **Yoga56/ai-sap-gateway**. This repo is only the MCP server. Read [docs/SAP_SIDE.md](docs/SAP_SIDE.md) first to see what must exist in the tenant.

An AI agent can do most of the install itself: see [AGENTS.md](AGENTS.md).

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
- Send external values: units as `PC`, dates as `2026-11-30`, numbers like supplier `1000042` (the server pads ALPHA fields). Goods receipt: PostingDate in an open period; StorageLocation when the PO item has none.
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
