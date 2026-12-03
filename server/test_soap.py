import json
import httpx
import pytest
import sap_mcp
import sap_write

CFG = json.load(open(__file__.replace("test_soap.py", "config.example.json")))
CFG["service_url"] = "http://sap.test/odata"
CFG["write"]["soap_base_url"] = "http://sap.test/soap"
CFG["write"]["odata_base_url"] = "http://sap.test/odata/sap"
HDR = {"CompanyCode": "M100", "DocumentDate": "2026-11-30", "PostingDate": "2026-11-30", "CurrencyCode": "IDR"}
ITEMS = [{"AccountType": "K", "APARAccount": "1000051", "FiscalYear": "2026", "AccountingDocument": "100000170", "AccountingDocumentItem": "1"},
         {"AccountType": "K", "APARAccount": "1000051", "FiscalYear": "2026", "AccountingDocument": "5100000009", "AccountingDocumentItem": "1"}]
SENT = []


def make(monkeypatch, rows, soap_reply=b"", status=200):
    for k, v in {"SAP_COMM_USER": "ru", "SAP_COMM_PASSWORD": "rp", "SAP_WRITE_USER": "wu", "SAP_WRITE_PASSWORD": "wp"}.items():
        monkeypatch.setenv(k, v)
    SENT.clear()

    def odata(req):
        return httpx.Response(200, json={"value": rows(req.url.params.get("$filter", ""))})

    def soap(req):
        SENT.append((str(req.url), req.headers.get("soapaction"), req.content.decode()))
        return httpx.Response(status, content=soap_reply)
    sap = sap_mcp.Sap(CFG, httpx.MockTransport(odata))
    return sap_write.Writer(CFG, reader=sap, soap_transport=httpx.MockTransport(soap), sleep=lambda s: None)


def open_rows(f):
    return [{"ClearingDate": None, "ClearingAccountingDocument": ""}]


def test_clear_validate_checks_items_are_open(monkeypatch):
    w = make(monkeypatch, open_rows)
    v = w.validate("clear", HDR, ITEMS)
    assert v["ok"] and "NOTHING was created" in v["status"] and any("Clearing" in l for l in v["will_be_or_was"])
    assert SENT == []  # validate never sends


def test_clear_validate_refuses_items_that_are_already_cleared_or_missing(monkeypatch):
    w = make(monkeypatch, lambda f: [{"ClearingDate": "2026-11-20", "ClearingAccountingDocument": "2000000001"}])
    v = w.validate("clear", HDR, ITEMS)
    assert not v["ok"] and any("already cleared by document 2000000001" in m for m in v["sap_messages"])
    w = make(monkeypatch, lambda f: [])
    assert any("not found" in m for m in w.validate("clear", HDR, ITEMS)["sap_messages"])


def test_clear_create_sends_soap_then_checks_until_cleared(monkeypatch):
    calls = []

    def rows(f):
        calls.append(f)
        # open for the validation (2 items) and the re-check before sending (2 items), then cleared on the second poll
        return open_rows(f) if len(calls) <= 5 else [{"ClearingDate": "2026-12-02", "ClearingAccountingDocument": "2000000009"}]
    w = make(monkeypatch, rows)
    w.validate("clear", HDR, ITEMS)
    c = w.create("clear", HDR, ITEMS)
    assert c["ok"] and "SUBMITTED" in c["status"] and any("CLEARED by document 2000000009" in l for l in c["after_check"])
    url, action, body = SENT[0]
    assert url.endswith("/journalentrybulkclearingreques") and "JournalEntryBulkClearingRequest" in action
    assert "<APARAccount>1000051</APARAccount>" not in body and "<APARAccount>0001000051</APARAccount>" in body  # padded
    assert "<AccountingDocument>0100000170</AccountingDocument>" in body and "<AccountingDocumentItem>1</AccountingDocumentItem>" in body


def test_clear_needs_validation_and_respects_limits(monkeypatch):
    w = make(monkeypatch, open_rows)
    with pytest.raises(sap_write.WriteError, match="Not validated"):
        w.create("clear", HDR, ITEMS)
    with pytest.raises(sap_write.WriteError, match="Company code"):
        w.validate("clear", {**HDR, "CompanyCode": "M999"}, ITEMS)
    with pytest.raises(sap_write.WriteError, match="account type"):
        w.validate("clear", HDR, [{**ITEMS[0], "AccountType": "X"}, ITEMS[1]])


def test_clear_check_is_read_only(monkeypatch):
    w = make(monkeypatch, open_rows)
    r = w.clear_check(HDR, ITEMS)
    assert "still OPEN" in r["items"][0] and SENT == []


JE_H = {"CompanyCode": "M100", "DocumentDate": "2026-11-30", "PostingDate": "2026-11-30", "DocumentHeaderText": "test"}
JE_I = [{"GLAccount": "11001000", "Amount": "1000", "Currency": "IDR", "DebitCreditCode": "S"},
        {"GLAccount": "21001000", "Amount": "1000", "Currency": "IDR", "DebitCreditCode": "H"}]
REPLY = (b'<Envelope xmlns="http://schemas.xmlsoap.org/soap/envelope/"><Body><JournalEntryBulkCreateConfirmation>'
         b'<JournalEntryCreateConfirmation><JournalEntryCreateConfirmation><AccountingDocument>100000321</AccountingDocument>'
         b'<CompanyCode>M100</CompanyCode><FiscalYear>2026</FiscalYear></JournalEntryCreateConfirmation>'
         b'<Log><Item><SeverityCode>1</SeverityCode><Note>Document posted</Note></Item></Log>'
         b'</JournalEntryCreateConfirmation></JournalEntryBulkCreateConfirmation></Body></Envelope>')


def test_je_must_balance_and_post_returns_the_document(monkeypatch):
    w = make(monkeypatch, open_rows, REPLY)
    with pytest.raises(sap_write.WriteError, match="do not balance"):
        w.validate("je", JE_H, [JE_I[0], {**JE_I[1], "Amount": "900"}])
    v = w.validate("je", JE_H, JE_I)
    assert v["ok"] and SENT == []
    c = w.create("je", JE_H, JE_I)
    assert c["ok"] and c["document_number"] == "100000321" and "POSTED" in c["status"]
    body = SENT[0][2]
    assert 'currencyCode="IDR"' in body and "<CreatedByUser>wu</CreatedByUser>" in body and "<BusinessTransactionType>RFBU" in body


def test_soap_error_is_reported_not_hidden(monkeypatch):
    fault = b'<Envelope xmlns="http://schemas.xmlsoap.org/soap/envelope/"><Body><Fault><faultstring>Posting period closed</faultstring></Fault></Body></Envelope>'
    w = make(monkeypatch, open_rows, fault, status=500)
    w.validate("je", JE_H, JE_I)
    c = w.create("je", JE_H, JE_I)
    assert not c["ok"] and "NOT created" in c["status"] and any("Posting period closed" in m for m in c["sap_messages"])


def test_je_debtor_and_tax_lines(monkeypatch):
    w = make(monkeypatch, open_rows, REPLY)
    items = [{"Debtor": "17100001", "Amount": "1110", "Currency": "IDR", "DebitCreditCode": "S"},
             {"GLAccount": "41001000", "Amount": "1000", "Currency": "IDR", "DebitCreditCode": "H"},
             {"TaxCode": "A1", "TaxBaseAmount": "1000", "Amount": "110", "Currency": "IDR", "DebitCreditCode": "H"}]
    assert w.validate("je", JE_H, items)["ok"]
    with pytest.raises(sap_write.WriteError, match="do not balance"):
        w.validate("je", JE_H, [items[0], items[1]])
    assert w.create("je", JE_H, items)["ok"]
    body = SENT[0][2]
    assert "<DebtorItem>" in body and "<Debtor>0017100001</Debtor>" in body and "<ProductTaxItem>" in body
    assert 'TaxBaseAmountInTransCrcy currencyCode="IDR">1000<' in body


def test_clear_customer_and_gl_items_are_checked_when_exposed(monkeypatch):
    w = make(monkeypatch, open_rows, b"")
    gl = {"GLAccount": "11001000", "FiscalYear": "2026", "AccountingDocument": "1", "AccountingDocumentItem": "1"}
    items = [{**ITEMS[0], "AccountType": "D"}, gl]
    v = w.validate("clear", HDR, items)  # entities not exposed yet: sent unchecked, with a warning
    assert v["ok"] and any("cannot be checked" in m for m in str(v).split("\n")) or "cannot be checked" in str(v)
    for e in ("CustomerAccountingItem", "GLAccountItem"):
        w.soap.reader.entities[e] = dict(w.soap.reader.entities["VendorAccountingItem"])
    states = w.soap.verify("clear", w.soap.clean("clear", HDR, items))
    assert [s["state"] for s in states] == ["open", "open"]


def test_delivery_create_post_and_reverse_goods_issue(monkeypatch):
    reply = b'{"d": {"DeliveryDocument": "80000012"}}'
    w = make(monkeypatch, lambda f: [{"SalesOrder": "x"}], reply)
    w.soap.reader.entities["SalesOrderItem"] = {"keys": ["SalesOrder", "SalesOrderItem"], "max_top": 5}
    items = [{"SalesOrder": "5", "SalesOrderItem": "10", "Quantity": "2", "Unit": "PC"}]
    assert w.validate("dlv", {}, items)["ok"] and SENT == []
    c = w.create("dlv", {}, items)
    assert c["ok"] and c["document_number"] == "80000012"
    posts = [x for x in SENT if x[2]]
    assert '"ReferenceSDDocument":"0000000005"' in posts[0][2] and '"ReferenceSDDocumentItem":"000010"' in posts[0][2]
    assert posts[0][0].endswith("/API_OUTBOUND_DELIVERY_SRV;v=0002/A_OutbDeliveryHeader")
    SENT.clear()
    assert w.validate("pgi", {"DeliveryDocument": "80000012"}, [])["ok"]
    assert w.create("pgi", {"DeliveryDocument": "80000012"}, [])["ok"]
    assert SENT[-1][0].endswith("PostGoodsIssue?DeliveryDocument='0080000012'")
    with pytest.raises(sap_write.WriteError, match="no items"):
        w.validate("rgi", {"DeliveryDocument": "1"}, items)


def test_delivery_unknown_order_item_and_sap_error(monkeypatch):
    w = make(monkeypatch, lambda f: [], b'{"error": {"message": {"value": "No stock"}}}', status=400)
    w.soap.reader.entities["SalesOrderItem"] = {"keys": ["SalesOrder", "SalesOrderItem"], "max_top": 5}
    items = [{"SalesOrder": "5", "SalesOrderItem": "10", "Quantity": "2"}]
    v = w.validate("dlv", {}, items)
    assert not v["ok"] and "not found" in str(v["sap_messages"])
    w = make(monkeypatch, lambda f: [{"SalesOrder": "5"}], b'{"error": {"message": {"value": "No stock"}}}', status=400)
    w.soap.reader.entities["SalesOrderItem"] = {"keys": ["SalesOrder", "SalesOrderItem"], "max_top": 5}
    w.validate("dlv", {}, items)
    c = w.create("dlv", {}, items)
    assert not c["ok"] and "No stock" in str(c["sap_messages"])


def test_credit_block_release_checks_list_and_limits(monkeypatch):
    row = {"SalesOrganization": "M100", "SoldToParty": "0001000010", "TotalNetAmount": "205000.00", "TransactionCurrency": "IDR"}
    reply = b'{"d": {"ReleaseCreditBlock": {"MessageType": "S", "Message": "Released"}}}'
    w = make(monkeypatch, lambda f: [], reply)
    w.soap.reader.entities["CreditBlockedSalesDocument"] = {"keys": ["SalesDocument"], "max_top": 5}
    assert "not in the credit blocked list" in str(w.validate("crrelease", {"SalesDocument": "100O100039"}, [])["sap_messages"])
    with pytest.raises(sap_write.WriteError, match="letters or digits"):
        w.validate("crrelease", {"SalesDocument": "1' or '1"}, [])
    for bad in ({"TotalNetAmount": "5000000"}, {"TransactionCurrency": "USD"}, {"SalesOrganization": "X"}):
        w = make(monkeypatch, lambda f: [{**row, **bad}], reply)
        w.soap.reader.entities["CreditBlockedSalesDocument"] = {"keys": ["SalesDocument"], "max_top": 5}
        assert not w.validate("crrelease", {"SalesDocument": "100O100039"}, [])["ok"]
    w = make(monkeypatch, lambda f: [row], reply)
    w.soap.reader.entities["CreditBlockedSalesDocument"] = {"keys": ["SalesDocument"], "max_top": 5}
    assert w.validate("crrelease", {"SalesDocument": "100O100039"}, [])["ok"] and SENT == []
    c = w.create("crrelease", {"SalesDocument": "100O100039"}, [])
    assert c["ok"] and "sales document 100O100039" in c["status"]
    assert SENT[-1][0].endswith("ReleaseCreditBlock?SalesDocument=%27100O100039%27&SDDocumentCategory=%27C%27") or SENT[-1][0].endswith("ReleaseCreditBlock?SalesDocument='100O100039'&SDDocumentCategory='C'")
