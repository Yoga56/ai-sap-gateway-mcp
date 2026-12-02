"""End-to-end: real MCP stdio client -> server process -> fake local OData V4 service (no SAP needed)."""
import asyncio
import base64
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SEEN = []


class Fake(BaseHTTPRequestHandler):
    def do_GET(self):
        u = urlparse(self.path)
        SEEN.append((u.path, parse_qs(u.query), self.headers.get("Authorization")))
        body = json.dumps({"value": [{"PurchaseOrder": "4500000001", "Supplier": "S1"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def test_stdio_round_trip(tmp_path):
    srv = HTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    cfg = json.load(open("config.example.json"))
    cfg.pop("write", None)  # e2e covers read tools only
    cfg["service_url"] = f"http://127.0.0.1:{srv.server_port}/svc"
    cfg["mask_fields"] = ["Supplier"]
    (tmp_path / "c.json").write_text(json.dumps(cfg))
    params = StdioServerParameters(command=sys.executable, args=["sap_mcp.py"], env={
        "AI_SAP_CONFIG": str(tmp_path / "c.json"), "SAP_COMM_USER": "cu", "SAP_COMM_PASSWORD": "pw"})

    async def run():
        async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
            await s.initialize()
            ok = await s.call_tool("sap_read", {"entity": "PurchaseOrderHeader", "filter": "PurchaseOrder eq '4500000001'", "top": 5})
            bad = await s.call_tool("sap_read", {"entity": "BusinessPartner"})
            return json.loads(ok.content[0].text), json.loads(bad.content[0].text)

    ok, bad = asyncio.run(run())
    srv.shutdown()
    assert ok == {"count": 1, "has_more": False, "value": [{"PurchaseOrder": "4500000001"}]}  # Supplier masked
    assert "not enabled" in bad["error"]
    path, q, auth = SEEN[0]
    assert path == "/svc/PurchaseOrderHeader" and q["$top"] == ["6"]
    assert auth == "Basic " + base64.b64encode(b"cu:pw").decode()
    assert len(SEEN) == 1  # the rejected entity never reached SAP
