#!/bin/sh
# Starts the MCP server over stdio. Passwords come from the environment or the macOS Keychain, never from a file.
DIR=$(cd "$(dirname "$0")" && pwd)
export AI_SAP_CONFIG="${AI_SAP_CONFIG:-$DIR/config.json}"
: "${SAP_COMM_USER:?set SAP_COMM_USER (the communication user)}"
if [ -z "$SAP_COMM_PASSWORD" ]; then
  # macOS: security add-generic-password -a "$USER" -s ai-sap-gateway -w   (prompts for the password)
  SAP_COMM_PASSWORD=$(security find-generic-password -a "$USER" -s ai-sap-gateway -w 2>/dev/null) || {
    echo "set SAP_COMM_PASSWORD or store it in the Keychain (see README)" >&2; exit 1; }
fi
export SAP_COMM_PASSWORD
# one user for read and write; set SAP_WRITE_USER / SAP_WRITE_PASSWORD to use a separate write user
export SAP_WRITE_USER="${SAP_WRITE_USER:-$SAP_COMM_USER}"
export SAP_WRITE_PASSWORD="${SAP_WRITE_PASSWORD:-$SAP_COMM_PASSWORD}"
if [ -x "$DIR/../.venv/bin/python" ]; then PY="$DIR/../.venv/bin/python"; else PY=python3; fi
exec "${AI_SAP_PYTHON:-$PY}" "$DIR/sap_mcp.py"
