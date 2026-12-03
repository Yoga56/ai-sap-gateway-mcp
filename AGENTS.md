# Instructions for an AI agent installing this MCP server

Goal: get the `sap-logistics` MCP server running for the user. Follow the steps in order. Full details are in `README.md`; this file says what you may do alone and where you must stop.

## Rules (never break these)
- Never ask the user to paste a password into the chat, never type or store one yourself, never write one into any file, command line argument or shell history. The user sets the password in their own terminal (step 5).
- Never call `sap_create`. While installing or testing, use only `sap_list_entities`, `sap_read`, `sap_count` and `sap_validate`. Creating documents is for the user, after they have seen the validate result.
- For a goods receipt where the PO item has no storage location, ask the user which one to use; never pick one yourself from past receipts or stock.
- For `cancel`, `reverseje`, `clear`, `je`, `gm`, `so`, `dlv`, `pgi`, `rgi`, `crcheck`, `crrelease`, `si*`, `bill*`, `pochg` and `sochg`: never choose the document, movement type, plant or storage location yourself; the user names them. Always validate, show the briefing, and wait for the user's yes before `sap_create`.
- Do not change anything in SAP. You cannot and should not create users, scenarios or arrangements.
- Do not commit `server/config.json` or `.mcp.json` (they are git-ignored; keep it so).

## Ask the user first (one message, all at once)
1. The tenant host (the part before `-api.s4hana.cloud.sap`).
2. The communication user name (not the password).
3. Whether the SAP side already exists (see `docs/SAP_SIDE.md`: read service, `ZAI_HTTP_TX`, scenarios, arrangements). If not, stop after step 3 and tell them it must be set up from the SAP repo (Yoga56/ai-sap-gateway) first.
4. Read-only or read and write. Read-only: delete the `write` block in the config.

## Steps
1. Clone: `git clone https://github.com/Yoga56/ai-sap-gateway-mcp.git` (public repo, no login needed; if the clone fails, report the error to the user. The SAP repo Yoga56/ai-sap-gateway is private and is not needed for the install). `cd` into it.
2. `python3 -m venv .venv` then `.venv/bin/pip install -r server/requirements.txt` (Python 3.10+).
3. From `server/`: `../.venv/bin/python -m pytest -q`. All tests must pass before you go on; they need no SAP connection.
4. `cp server/config.example.json server/config.json`, replace `<tenant>` in both `service_url` values with the host from the user. Apply the read-only choice.
5. **Hand back to the user.** Tell them to run in their own terminal (macOS), and wait for them to say it is done:
   `security add-generic-password -a "$USER" -s ai-sap-gateway -w`
   On other systems they set `SAP_COMM_PASSWORD` in the environment that starts the client; do not set it for them.
6. Smoke test, only after step 5 is confirmed: `SAP_COMM_USER=<user> .venv/bin/python server/smoke.py server/config.json` with the password coming from the environment or Keychain through `server/run.sh` (do not put it on the command line). Expect `OK` for every entity. Report any `FAIL` with its message; 401 means wrong credentials or inactive arrangement, 403 means missing authorizations.
7. Register the server: `claude mcp add sap-logistics -e SAP_COMM_USER=<user> -- <absolute path>/server/run.sh`, or copy `.mcp.json.example` to `.mcp.json` and fix the path. Tell the user to restart the client and approve the server.
   Other clients (for example Antigravity): they take the same `mcpServers` entry as `.mcp.json.example` (`command` = absolute path of `server/run.sh`, `env` with `SAP_COMM_USER`). Add it in the client's MCP settings (its raw MCP config), not in a repo file; do not put the password there. Tested: an Antigravity agent installed this and read all 14 entities. The settings screen differs per client and per version, so if you cannot find it, ask the user to open it.
   For `clear`, after `sap_create` report the check result; if items are still open, say so and call `sap_clear_check` later, never send a second clearing.
8. After the restart, verify with `sap_list_entities`, then `sap_count` on one entity. For write: one `sap_validate` with the user's own sample data; show them the result and stop.

## Report at the end
What you did, which steps the user still has to do, test and smoke results, and anything unverified (for example, the SAP side was not checked by you).
