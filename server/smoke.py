"""Live smoke test: read 1 row from every enabled entity. Prints field names and counts, never values.
Usage (credentials in env): python smoke.py [config.json]"""
import json
import sys

import sap_mcp

cfg = json.load(open(sys.argv[1] if len(sys.argv) > 1 else "config.json"))
sap = sap_mcp.Sap(cfg)
for name in cfg["entities"]:
    try:
        r = sap.read(name, top=1)
        row = r["value"][0] if r["value"] else {}
        print(f"OK   {name}: rows={r['count']} more={r['has_more']} fields={len(row)} {sorted(row)}")
    except sap_mcp.SapError as e:
        print(f"FAIL {name}: {e}")

# filter syntax check against the first purchase order key, value not printed
try:
    po = sap.read("PurchaseOrderHeader", top=1)["value"][0]["PurchaseOrder"]
    f = sap.read("PurchaseOrderHeader", filter=f"PurchaseOrder eq '{po}'", select="PurchaseOrder,CompanyCode")
    it = sap.read("PurchaseOrderItem", filter=f"PurchaseOrder eq '{po}'", top=5)
    print(f"OK   filter: header rows={f['count']}, item rows for same PO={it['count']}")
except (sap_mcp.SapError, IndexError, KeyError) as e:
    print(f"FAIL filter: {e}")
