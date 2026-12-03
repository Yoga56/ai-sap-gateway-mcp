import pathlib
import json
import httpx
import pytest
import sap_mcp

CFG = json.load(open(__file__.replace("test_sap_mcp.py", "config.example.json")))
CFG["mask_fields"] = ["Supplier"]


def make(handler, monkeypatch):
    monkeypatch.setenv("SAP_COMM_USER", "u")
    monkeypatch.setenv("SAP_COMM_PASSWORD", "p")
    return sap_mcp.Sap(CFG, httpx.MockTransport(handler))


def test_read_caps_top_masks_and_encodes(monkeypatch):
    seen = {}

    def h(req):
        seen["url"] = req.url
        return httpx.Response(200, json={"@odata.context": "x", "@odata.nextLink": "n",
                                         "value": [{"PurchaseOrder": "1", "Supplier": "S", "@odata.etag": "e"}]})
    out = make(h, monkeypatch).read("PurchaseOrderHeader", filter="PurchaseOrder eq '1'&$top=9999", top=5000)
    assert seen["url"].params["$top"] == "101"  # capped at 100 by config, plus 1 probe row
    assert seen["url"].params["$filter"] == "PurchaseOrder eq '1'&$top=9999"  # '&' stayed inside the value
    assert out == {"count": 1, "has_more": True, "next_skip": 1, "value": [{"PurchaseOrder": "1"}]}


def test_rejects_unlisted_entity_and_bad_select(monkeypatch):
    s = make(lambda r: httpx.Response(500), monkeypatch)
    with pytest.raises(sap_mcp.SapError):
        s.read("BusinessPartner")
    with pytest.raises(sap_mcp.SapError):
        s.read("SalesOrderHeader", select="SalesOrder;drop")


def test_sap_error_message_no_secret(monkeypatch):
    s = make(lambda r: httpx.Response(403, json={"error": {"message": {"value": "No authorization"}}}), monkeypatch)
    with pytest.raises(sap_mcp.SapError, match="403: No authorization"):
        s.read("SalesOrderHeader")


def test_has_more_from_probe_row(monkeypatch):
    rows = [{"SalesOrder": str(i)} for i in range(3)]
    s = make(lambda r: httpx.Response(200, json={"value": rows}), monkeypatch)
    out = s.read("SalesOrderHeader", top=2)
    assert out["count"] == 2 and out["has_more"] is True


def test_count_asks_for_count_only(monkeypatch):
    seen = {}

    def h(req):
        seen["p"] = req.url.params
        return httpx.Response(200, json={"@odata.count": 7, "value": []})
    out = make(h, monkeypatch).count("SalesOrderHeader", "SalesOrder eq '1'")
    assert out == {"count": 7}
    assert seen["p"]["$top"] == "0" and seen["p"]["$count"] == "true" and seen["p"]["$filter"] == "SalesOrder eq '1'"
    with pytest.raises(sap_mcp.SapError):
        make(h, monkeypatch).count("Nope")


def test_new_entities_are_in_config():
    for e in ("SupplierInvoiceHeader", "SupplierInvoiceItem", "PurchaseOrderHistory", "PurchaseOrderChangeDocument",
              "VendorAccountingItem", "SalesDocumentFlow", "FactoryCalendar"):
        assert CFG["entities"][e]["keys"] and CFG["entities"][e]["max_top"] > 0


def test_hub_v2_entity_uses_its_own_service_and_layout(monkeypatch):
    seen = {}

    def h(req):
        seen["url"] = req.url
        return httpx.Response(200, json={"d": {"results": [{"DeliveryDocument": "80000001"}]}})
    out = make(h, monkeypatch).read("OutboundDelivery", filter="DeliveryDocument eq '80000001'")
    assert "API_OUTBOUND_DELIVERY_SRV" in str(seen["url"]) and str(seen["url"]).split("?")[0].endswith("/A_OutbDeliveryHeader")
    assert seen["url"].params["$format"] == "json" and out["value"] == [{"DeliveryDocument": "80000001"}]


def test_status_meanings_beside_untouched_rows(monkeypatch):
    rows = [{"TotalCreditCheckStatus": "B", "OverallSDProcessStatus": "B"},
            {"TotalCreditCheckStatus": "Z", "OverallSDProcessStatus": ""}]
    out = make(lambda r: httpx.Response(200, json={"value": rows}), monkeypatch).read("SalesOrderHeader")
    assert out["value"] == rows
    assert out["status_meanings"] == {  # unknown code Z gets no guess
        "TotalCreditCheckStatus": {"B": "Checked and not approved (blocked)"},
        "OverallSDProcessStatus": {"B": "Partially processed", "": "Not relevant"}}


def test_paging_and_default_fields(monkeypatch):
    seen = []

    def h(req):
        seen.append(dict(req.url.params))
        return httpx.Response(200, json={"value": [{"SalesOrder": str(i)} for i in range(3)]})
    sap = make(h, monkeypatch)
    sap.entities = {"E": {"keys": ["SalesOrder"], "max_top": 2, "select": "SalesOrder"}}
    out = sap.read("E", orderby="CreationDate desc", top=2, skip=4)
    assert out["next_skip"] == 6 and seen[-1]["$skip"] == "4" and seen[-1]["$select"] == "SalesOrder"
    assert seen[-1]["$orderby"] == "CreationDate desc,SalesOrder"
    sap.read("E", select="*")
    assert "$select" not in seen[-1] and "$skip" not in seen[-1]


def test_save_reads_every_page_into_a_file(monkeypatch, tmp_path):
    data = [{"SalesOrder": str(i)} for i in range(5)]

    def h(req):
        s, t = int(req.url.params.get("$skip", 0)), int(req.url.params["$top"])
        return httpx.Response(200, json={"value": data[s:s + t]})
    sap = make(h, monkeypatch)
    sap.entities = {"E": {"keys": ["SalesOrder"], "max_top": 2}}
    sap.save_dir = tmp_path
    out = sap.save("E")
    assert out["count"] == 5 and not out["has_more"] and len(out["sample"]) == 3
    assert json.loads(pathlib.Path(out["file"]).read_text()) == data
    sap.save_max_rows = 3
    out = sap.save("E")
    assert out["count"] == 4 and out["has_more"] and out["next_skip"] == 4
    with pytest.raises(sap_mcp.SapError):
        sap.save("../x")
