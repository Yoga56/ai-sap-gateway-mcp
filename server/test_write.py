import json
import httpx
import pytest
import sap_write

CFG = json.load(open(__file__.replace("test_write.py", "config.example.json")))
ITEM = {"Plant": "M110", "Material": "RM01", "Quantity": "10", "BaseUnit": "PC", "Price": "5.50", "Currency": "IDR"}
CALLS = []


def make(monkeypatch, result=None, clock=lambda: 0.0):
    monkeypatch.setenv("SAP_WRITE_USER", "wu")
    monkeypatch.setenv("SAP_WRITE_PASSWORD", "wp")
    monkeypatch.setenv("AI_SAP_REQUESTED_BY", "alex")
    CALLS.clear()

    def h(req):
        CALLS.append((req.method, req.url.params.get("mode"), req.headers.get("x-csrf-token"), req.content))
        if req.method == "GET":
            return httpx.Response(200, json={}, headers={"x-csrf-token": "TOK"})
        return httpx.Response(200, json=result or {"Status": "OK", "DocumentNumber": "1000000007", "Messages": []})
    return sap_write.Writer(CFG, httpx.MockTransport(h), clock=clock)


def test_validate_then_create_with_briefing(monkeypatch):
    w = make(monkeypatch)
    v = w.validate("pr", {"Type": "NB", "Description": "Spare parts"}, [ITEM])
    assert v["ok"] and "NOTHING was created" in v["status"]
    assert "Approx. total: 55.00 IDR" in v["will_be_or_was"][-1]
    assert any("Check the summary" in m for m in v["you_must"])
    c = w.create("pr", {"Type": "NB", "Description": "Spare parts"}, [ITEM])
    assert c["document_number"] == "1000000007" and "CREATED" in c["status"]
    assert c["be_aware"] and c["you_must"] and c["requested_by"] == "alex"
    posts = [x for x in CALLS if x[0] == "POST"]
    assert posts[0][2] == "TOK" and posts[0][1] == "validate" and posts[1][1] == "create"
    assert b'"RequestedBy": "alex"' in posts[1][3] or b'"RequestedBy":"alex"' in posts[1][3]


def test_create_needs_matching_fresh_validation(monkeypatch):
    t = [0.0]
    w = make(monkeypatch, clock=lambda: t[0])
    with pytest.raises(sap_write.WriteError, match="Not validated"):
        w.create("pr", {}, [ITEM])
    w.validate("pr", {}, [ITEM])
    with pytest.raises(sap_write.WriteError, match="Not validated"):
        w.create("pr", {}, [{**ITEM, "Quantity": "11"}])  # changed data
    t[0] = 601  # validation window is 600 s
    with pytest.raises(sap_write.WriteError, match="Not validated"):
        w.create("pr", {}, [ITEM])
    w.validate("pr", {}, [ITEM])
    w.create("pr", {}, [ITEM])
    with pytest.raises(sap_write.WriteError, match="Not validated"):
        w.create("pr", {}, [ITEM])  # one validation allows one create


def test_sap_errors_block_and_unknown_fields_rejected(monkeypatch):
    w = make(monkeypatch, result={"Status": "ERROR", "Messages": [{"Severity": "E", "Text": "Plant missing"}]})
    v = w.validate("pr", {}, [ITEM])
    assert not v["ok"] and v["sap_messages"] == ["E: Plant missing"] and v["be_aware"] == []
    with pytest.raises(sap_write.WriteError, match="Not validated"):
        w.create("pr", {}, [ITEM])  # failed validation does not unlock create
    with pytest.raises(sap_write.WriteError, match="not allowed"):
        w.validate("pr", {}, [{**ITEM, "Evil": "x"}])
    with pytest.raises(sap_write.WriteError, match="items are allowed"):
        w.validate("pr", {}, [])


def test_po_and_sub_items_are_sent_as_name_value_pairs(monkeypatch):
    w = make(monkeypatch)
    item = {"Plant": "M110", "Quantity": "2", "BaseUnit": "PC", "Price": "9", "Currency": "IDR", "SubItems": [{"CostCenter": "CC1", "Quantity": "2"}]}
    w.validate("pr", {"Type": "NB"}, [item])
    w.validate("po", {"Type": "NB", "Supplier": "S1"}, [{k: v for k, v in item.items() if k != "SubItems"}])
    first, second = [json.loads(c[3]) for c in CALLS if c[0] == "POST"]
    assert first["Action"] == "PR" and first["Header"] == [{"Name": "PurchaseRequisitionType", "Value": "NB"}]
    assert first["Items"][0]["Children"] == [{"Fields": [{"Name": "CostCenter", "Value": "CC1"}, {"Name": "Quantity", "Value": "2"}]}]
    assert second["Action"] == "PO" and {"Name": "NetPriceAmount", "Value": "9"} in second["Items"][0]["Fields"]
    with pytest.raises(sap_write.WriteError, match="Fields not allowed"):  # SubItems exist only where the action has a sub_item_map
        w.validate("po", {}, [item])
    with pytest.raises(sap_write.WriteError, match="Unknown action"):
        w.validate("xx", {}, [item])


def test_message_class_and_number_are_shown(monkeypatch):
    w = make(monkeypatch, result={"Status": "ERROR", "Messages": [{"Severity": "E", "Text": "No auth", "MsgId": "ME", "MsgNo": "100", "MsgV1": "M_BANF_WRK", "MsgV2": "", "MsgV3": "", "MsgV4": ""}]})
    assert w.validate("pr", {}, [ITEM])["sap_messages"] == ["E: No auth [ME 100; M_BANF_WRK]"]


def test_goods_movement_receipt_maps_fields_and_has_no_price_in_briefing(monkeypatch):
    w = make(monkeypatch)
    item = {"MovementType": "101", "RefDocType": "B", "PurchaseOrder": "4500000625", "PurchaseOrderItem": "10",
            "Plant": "M110", "Quantity": "1", "BaseUnit": "PC"}
    v = w.validate("gm", {"MovementCode": "01", "PostingDate": "2026-12-02"}, [item])
    assert v["ok"] and v["will_be_or_was"][0] == "Goods movement" and "price" not in v["will_be_or_was"][1]
    body = json.loads([c[3] for c in CALLS if c[0] == "POST"][0])
    assert body["Action"] == "GM" and {"Name": "GoodsMovementCode", "Value": "01"} in body["Header"]
    assert {"Name": "QuantityInEntryUnit", "Value": "1"} in body["Items"][0]["Fields"]


def test_cancel_has_no_items_and_shows_the_document(monkeypatch):
    w = make(monkeypatch)
    v = w.validate("cancel", {"MaterialDocument": "5000000845", "MaterialDocumentYear": "2026", "PostingDate": "2026-11-30"}, [])
    assert v["ok"] and "5000000845" in " ".join(v["will_be_or_was"])
    with pytest.raises(sap_write.WriteError, match="no items"):
        w.validate("cancel", {"MaterialDocument": "5000000845"}, [ITEM])
    c = w.create("cancel", {"MaterialDocument": "5000000845", "MaterialDocumentYear": "2026", "PostingDate": "2026-11-30"}, [])
    assert "CREATED" in c["status"] and any("CANCELS" in m for m in c["be_aware"])


def test_reverse_journal_entry_has_no_items(monkeypatch):
    w = make(monkeypatch)
    h = {"CompanyCode": "M100", "FiscalYear": "2026", "AccountingDocument": "100000321", "PostingDate": "2026-11-30", "ReversalReason": "01"}
    v = w.validate("reverseje", h, [])
    assert v["ok"] and "100000321" in " ".join(v["will_be_or_was"])
    c = w.create("reverseje", h, [])
    assert "CREATED" in c["status"] and any("REVERSES" in m for m in c["be_aware"])


def test_supplier_invoice_actions_are_configured_and_checked():
    import json
    c = json.load(open(__file__.replace("test_write.py", "config.example.json")))["write"]["actions"]
    for k in ("si", "sipost", "sirelease", "sidelete", "sicancel"):
        assert c[k]["header_map"] and c[k]["aware"]
    assert c["sicancel"]["max_items"] == 0 and "ReversalReason" in c["sicancel"]["header_map"]


def test_change_actions_allow_header_only_and_billing_is_configured():
    import json
    w = json.load(open(__file__.replace("test_write.py", "config.example.json")))["write"]
    for k in ("bill", "billpost", "pochg", "sochg"):
        assert w["actions"][k]["header_map"] and w["actions"][k]["aware"]
    assert w["actions"]["pochg"]["items_optional"] and w["actions"]["billpost"]["max_items"] == 0


def test_header_only_change_is_sent_without_items(monkeypatch):
    w = make(monkeypatch)
    assert w.validate("pochg", {"PurchaseOrder": "4500000001", "PaymentTerms": "0001"}, [])["ok"]
    with pytest.raises(sap_write.WriteError, match="not allowed"):
        w.validate("pochg", {"Supplier": "x"}, [])


def test_change_briefing_shows_sent_fields_and_says_changed(monkeypatch):
    w = make(monkeypatch)
    clean = {"header": {"PurchaseOrder": "4500000001"}, "items": [{"Text": "x"}]}
    assert w._summary("pochg", clean)[-1] == "Item 1: Text x"
    assert w._brief("pochg", clean, {"DocumentNumber": "4500000001"}, created=True)["status"].startswith("CHANGED in SAP")
