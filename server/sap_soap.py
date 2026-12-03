"""SOAP actions of the write tools: clearing of open items and posting of a journal entry.

Outbound delivery (create from a sales order, post and reverse goods issue) is the same pattern over the OData V2 API
API_OUTBOUND_DELIVERY_SRV (scenario SAP_COM_0106, found on the Business Accelerator Hub), because the released BDEF has no create.
The SOAP actions are SAP-delivered inbound SOAP services of communication scenario SAP_COM_0002 (Finance - Posting Integration),
not RAP business objects, so the Python server calls them itself with the same communication user.
Everything that varies (endpoint, limits, allowed company codes and accounts, defaults) comes from the action's config block.

Checked on 2 Dec 2026 against the WSDLs of the tenant (docs/wsdl): endpoints, SOAPAction, namespaces, element names and the strict element order (a generated request validates against the schema). Child elements are unqualified, as the schema says. Not run against SAP yet; the response is read
generically (its element names match the WSDL).
"""
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

import httpx

NS = "http://sap.com/xi/SAPSCORE/SFIN"
ENV = "http://schemas.xmlsoap.org/soap/envelope/"


class SoapError(Exception):
    pass


def _digits(v, n):
    """Document numbers: the AI may send them without leading zeros."""
    v = str(v).strip()
    return v.zfill(n) if v.isdigit() else v


def _el(parent, name, text=None, **attrs):
    e = ET.SubElement(parent, name, {k: str(v) for k, v in attrs.items()})
    if text is not None:
        e.text = str(text)
    return e


def _local(tag):
    return tag.rsplit("}", 1)[-1]


class Soap:
    def __init__(self, cfg_write, reader, transport=None, sleep=time.sleep):
        self.w = cfg_write
        self.reader = reader  # the read client: used to check and verify clearing against the open items
        self.sleep = sleep
        self.base = cfg_write.get("soap_base_url", "").rstrip("/")
        self.odata_base = cfg_write.get("odata_base_url", "").rstrip("/")
        import os
        self.user = os.environ[cfg_write["user_env"]]
        self.client = httpx.Client(auth=(self.user, os.environ[cfg_write["password_env"]]),
                                   timeout=cfg_write.get("timeout_s", 60), transport=transport)

    def kinds(self):
        return {k for k, a in self.w["actions"].items() if a.get("transport") in ("soap", "odata")}

    # --- input checks (trust boundary) ---
    def clean(self, kind, header, items):
        a = self.w["actions"][kind]
        bad = set(header) - set(a["header_fields"])
        if bad:
            raise SoapError(f"Header fields not allowed: {sorted(bad)}. Allowed: {sorted(a['header_fields'])}")
        h = {**a.get("defaults", {}), **header}
        missing = [f for f in a["header_required"] if not h.get(f)]
        if missing:
            raise SoapError(f"Header fields required: {missing}")
        lo = a.get("min_items", 2)
        if not lo <= len(items) <= a["max_items"]:
            raise SoapError(f"Between {lo} and {a['max_items']} items are required" if a["max_items"] else "This action takes header fields only, no items")
        if a.get("company_codes") and h["CompanyCode"] not in a["company_codes"]:
            raise SoapError(f"Company code {h['CompanyCode']} is not allowed. Allowed: {a['company_codes']}")
        return getattr(self, f"_clean_{a.get('clean', kind)}")(a, h, items)

    def _clean_clear(self, a, h, items):
        out = []
        for i, it in enumerate(items, 1):
            apar = "AccountType" in it
            allowed = a["apar_fields"] if apar else a["gl_fields"]
            need = a["apar_required"] if apar else a["gl_required"]
            if set(it) - set(allowed) or [f for f in need if f not in it]:
                raise SoapError(f"Item {i}: allowed fields {sorted(allowed)}, required {need}")
            if apar and it["AccountType"] not in a["account_types"]:
                raise SoapError(f"Item {i}: account type {it['AccountType']} is not allowed. Allowed: {a['account_types']}")
            if not apar and not a.get("allow_gl_items", False):
                raise SoapError(f"Item {i}: clearing of G/L account items is not enabled in the configuration")
            n = dict(it)
            n["AccountingDocument"] = _digits(it["AccountingDocument"], 10)
            n["AccountingDocumentItem"] = _digits(it["AccountingDocumentItem"], 3)
            if apar:
                n["APARAccount"] = _digits(it["APARAccount"], 10)
            out.append(n)
        return {"header": h, "items": out}

    @staticmethod
    def _je_kind(it):
        """Item type of a journal entry line, from its key field."""
        return next((k for k, f in (("creditor", "Creditor"), ("debtor", "Debtor"), ("tax", "TaxBaseAmount")) if f in it), "gl")

    def _clean_dlv(self, a, h, items):
        """Delivery from sales order items: the order and item are checked in SAP (check)."""
        out = []
        for i, it in enumerate(items, 1):
            if set(it) - set(a["item_fields"]) or [f for f in a["item_required"] if f not in it]:
                raise SoapError(f"Item {i}: allowed fields {sorted(a['item_fields'])}, required {a['item_required']}")
            try:
                if Decimal(str(it["Quantity"])) <= 0:
                    raise InvalidOperation
            except InvalidOperation:
                raise SoapError(f"Item {i}: Quantity must be a number above 0") from None
            out.append({**it, "SalesOrder": _digits(it["SalesOrder"], 10), "SalesOrderItem": _digits(it["SalesOrderItem"], 6)})
        return {"header": h, "items": out}

    def _clean_pgi(self, a, h, items):
        return {"header": {**h, "DeliveryDocument": _digits(h["DeliveryDocument"], 10)}, "items": []}

    def _clean_credit(self, a, h, items):
        # both values go into a URL and a filter: letters and digits only
        doc, cat = _digits(h["SalesDocument"], 10), str(h["SDDocumentCategory"])
        if not re.fullmatch(r"[A-Za-z0-9]{1,10}", doc):
            raise SoapError("SalesDocument must be up to 10 letters or digits")
        if cat not in a["categories"]:
            raise SoapError(f"Document category {cat} is not allowed. Allowed: {a['categories']}")
        return {"header": {"SalesDocument": doc, "SDDocumentCategory": cat}, "items": []}

    def _check_credit(self, a, h):
        """The document must be in SAP's credit blocked list, and within the configured limits."""
        rows = self.reader.read(a["check_entity"], filter=f"SalesDocument eq '{h['SalesDocument']}'", top=1)["value"]
        if not rows:
            return [("E", f"Sales document {h['SalesDocument']} is not in the credit blocked list")]
        row = rows[0]
        org, amount, curr = row.get("SalesOrganization"), row.get("TotalNetAmount"), row.get("TransactionCurrency")
        msgs = [("I", f"Blocked: customer {row.get('SoldToParty')}, {amount} {curr}, sales organization {org}")]
        if org not in a["sales_organizations"]:
            msgs.append(("E", f"Sales organization {org} is not allowed. Allowed: {a['sales_organizations']}"))
        if "max_amount" in a:
            top = a["max_amount"].get(curr)
            if top is None or amount in (None, "") or Decimal(str(amount)) > Decimal(str(top)):
                msgs.append(("E", f"Amount {amount} {curr} is above the release limit or has no limit configured: release it in SAP"))
        return msgs

    def _clean_je(self, a, h, items):
        out, totals = [], {}
        for i, it in enumerate(items, 1):
            kind = self._je_kind(it)
            allowed, need = a[f"{kind}_fields"], a[f"{kind}_required"]
            if set(it) - set(allowed) or [f for f in need if f not in it]:
                raise SoapError(f"Item {i}: allowed fields {sorted(allowed)}, required {need}")
            if kind == "gl" and a.get("gl_accounts") and it["GLAccount"] not in a["gl_accounts"]:
                raise SoapError(f"Item {i}: G/L account {it['GLAccount']} is not allowed")
            if it["DebitCreditCode"] not in ("S", "H"):
                raise SoapError(f"Item {i}: DebitCreditCode must be S (debit) or H (credit)")
            try:
                amt = Decimal(str(it["Amount"]))
                if kind == "tax":
                    Decimal(str(it["TaxBaseAmount"]))
            except InvalidOperation:
                raise SoapError(f"Item {i}: Amount must be a number") from None
            if amt <= 0 or (a.get("max_amount") and amt > Decimal(str(a["max_amount"]))):
                raise SoapError(f"Item {i}: Amount must be above 0 and at most {a.get('max_amount', 'unlimited')}")
            totals[it["Currency"]] = totals.get(it["Currency"], Decimal(0)) + (amt if it["DebitCreditCode"] == "S" else -amt)
            n = dict(it)
            for k in ("Creditor", "Debtor"):
                if k in it:
                    n[k] = _digits(it[k], 10)
            out.append(n)
        unbalanced = {c: str(v) for c, v in totals.items() if v != 0}
        if unbalanced:
            raise SoapError(f"Debits and credits do not balance (difference per currency, tax lines included): {unbalanced}")
        return {"header": h, "items": out}

    # --- checks against SAP data (validate step: nothing is sent) ---
    def check(self, kind, clean):
        """Messages (severity, text) from reading SAP. For clearing: every supplier item must exist and still be open."""
        if kind == "dlv":
            msgs, ent = [], self.w["actions"][kind]["check_entity"]
            for i, it in enumerate(clean["items"], 1):
                f = f"SalesOrder eq '{it['SalesOrder']}' and SalesOrderItem eq '{it['SalesOrderItem']}'"
                if not self.reader.read(ent, filter=f, select="SalesOrder", top=1)["value"]:
                    msgs.append(("E", f"Item {i}: sales order item {it['SalesOrder']}/{it['SalesOrderItem']} not found in SAP"))
            return msgs
        if self.w["actions"][kind].get("clean") == "credit":
            return self._check_credit(self.w["actions"][kind], clean["header"])
        if kind != "clear":
            return []
        v = self.w["actions"][kind].get("verify", {})
        msgs = []
        for i, st in enumerate(self.verify(kind, clean), 1):
            if st["state"] == "cleared":
                msgs.append(("E", f"Item {i}: already cleared by document {st['clearing_document']} on {st['clearing_date']}"))
            elif st["state"] == "not_found":
                msgs.append(("E", f"Item {i}: open item not found in SAP (document, year or item wrong)"))
            elif st["state"] == "unchecked":
                msgs.append(("W", f"Item {i}: cannot be checked here (no read entity for this item type in verify.entities); SAP checks it when clearing"))
        return msgs

    def verify(self, kind, clean):
        """State of every item of a clearing request: open, cleared (with document and date), not_found or unchecked."""
        a = self.w["actions"][kind]
        v = a.get("verify", {})
        res = []
        for it in clean["items"]:
            entity = v.get("entities", {}).get(it.get("AccountType", "S"))  # no AccountType = G/L item
            if not entity or entity not in getattr(self.reader, "entities", {entity: 1}):  # not exposed yet: send unchecked
                res.append({"state": "unchecked"})
                continue
            f = (f"CompanyCode eq '{clean['header']['CompanyCode']}' and AccountingDocument eq '{it['AccountingDocument']}'"
                 f" and FiscalYear eq '{it['FiscalYear']}' and AccountingDocumentItem eq '{it['AccountingDocumentItem']}'")
            rows = self.reader.read(entity, filter=f, select="ClearingDate,ClearingAccountingDocument", top=1)["value"]
            if not rows:
                res.append({"state": "not_found"})
                continue
            doc, date = rows[0].get("ClearingAccountingDocument") or "", rows[0].get("ClearingDate") or ""
            cleared = bool(doc) or bool(date and not str(date).startswith("0000"))
            res.append({"state": "cleared" if cleared else "open", "clearing_document": doc, "clearing_date": date})
        return res

    def verify_after(self, kind, clean):
        """After sending: SAP clears asynchronously, so poll the open items a few times before giving up."""
        v = self.w["actions"][kind].get("verify", {})
        states = []
        for attempt in range(v.get("tries", 5)):
            if attempt:
                self.sleep(v.get("wait_s", 3))
            states = self.verify(kind, clean)
            checkable = [s for s in states if s["state"] != "unchecked"]
            if checkable and all(s["state"] == "cleared" for s in checkable):
                break
        return states

    # --- summary for the briefing ---
    def summary(self, kind, clean):
        a = self.w["actions"][kind]
        h = clean["header"]
        if a["transport"] == "odata":
            lines = [f"{a.get('label', kind)}: " + (", ".join(f"{k} {v}" for k, v in h.items()) or "from the items below")]
        else:
            lines = [f"{a.get('label', kind)}: company code {h.get('CompanyCode')}, posting date {h.get('PostingDate')}"
                     + (f", {h['DocumentHeaderText']}" if h.get("DocumentHeaderText") else "")]
        for i, it in enumerate(clean["items"], 1):
            lines.append(f"Item {i}: " + ", ".join(f"{k} {v}" for k, v in it.items()))
        return lines

    # --- sending ---
    def send(self, kind, clean):
        a = self.w["actions"][kind]
        if a["transport"] == "odata":
            return self._send_odata(a, kind, clean)
        body = getattr(self, f"_xml_{kind}")(a, clean)
        url = f"{self.base}/{a['endpoint']}"
        try:
            r = self.client.post(url, content=body, headers={"Content-Type": "text/xml; charset=utf-8", "SOAPAction": a.get("soap_action", '""')})
        except httpx.HTTPError as e:
            raise SoapError(f"SAP not reachable: {type(e).__name__}") from None
        return self._read_response(r)

    def _send_odata(self, a, kind, clean):
        """OData V2 write: fetch a CSRF token (the client keeps the session cookie), then POST."""
        svc = f"{self.odata_base}/{a['service']}"
        try:
            t = self.client.get(svc + "/", headers={"X-CSRF-Token": "Fetch", "Accept": "application/json"}).headers.get("x-csrf-token", "")
            h = {"X-CSRF-Token": t, "Accept": "application/json", "Content-Type": "application/json"}
            if a["clean"] == "dlv":
                items = [{"ReferenceSDDocument": i["SalesOrder"], "ReferenceSDDocumentItem": i["SalesOrderItem"],
                          "ActualDeliveryQuantity": str(i["Quantity"]), **({"DeliveryQuantityUnit": i["Unit"]} if i.get("Unit") else {})}
                         for i in clean["items"]]
                body = {**{k: v for k, v in clean["header"].items()}, "to_DeliveryDocumentItem": items}
                r = self.client.post(f"{svc}/{a['entity']}", json=body, headers=h)
            else:
                query = "&".join(f"{k}='{v}'" for k, v in clean["header"].items())
                r = self.client.post(f"{svc}/{a['function']}?{query}", headers=h)
        except httpx.HTTPError as e:
            raise SoapError(f"SAP not reachable: {type(e).__name__}") from None
        out = {"http": r.status_code, "messages": [], "document": "", "fiscal_year": "", "company_code": ""}
        try:
            j = r.json()
        except ValueError:
            j = {}
        d = j.get("d") or {}
        sent = clean["header"].get("DeliveryDocument") or clean["header"].get("SalesDocument", "")
        out["document"] = d.get("DeliveryDocument") or (sent if r.status_code < 400 else "")
        if a["clean"] == "credit":  # the actions answer with MessageType and Message, possibly wrapped
            answers = d.get("results") or [d.get(a["function"], d)]
            out["messages"] += [("E" if x.get("MessageType") in ("E", "A") else x.get("MessageType") or "I", x["Message"])
                                for x in answers if x.get("Message")]
        err = j.get("error") or {}
        if err:
            out["messages"].append(("E", (err.get("message") or {}).get("value") or str(err.get("code", "error"))))
            out["messages"] += [("E", x["message"]) for x in (err.get("innererror") or {}).get("errordetails", []) if x.get("message")]
        if r.status_code >= 400 and not out["messages"]:
            out["messages"].append(("E", f"SAP returned {r.status_code}"))
        return out

    @staticmethod
    def _envelope(root_name):
        env = ET.Element(f"{{{ENV}}}Envelope")
        root = ET.SubElement(ET.SubElement(env, f"{{{ENV}}}Body"), f"{{{NS}}}{root_name}")
        return env, root

    @staticmethod
    def _header(parent):
        _el(_el(parent, "MessageHeader"), "CreationDateTime", datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))

    def _xml_clear(self, a, clean):
        h = clean["header"]
        env, root = self._envelope("JournalEntryBulkClearingRequest")
        self._header(root)
        msg = _el(root, "JournalEntryClearingRequest")
        self._header(msg)
        je = _el(msg, "JournalEntry")
        for f in ("CompanyCode", "AccountingDocumentType", "DocumentDate", "PostingDate", "CurrencyCode", "DocumentHeaderText", "ReferenceDocument"):
            if h.get(f):
                _el(je, f, h[f])
        # the WSDL sequence has all GLItems before the APARItems (checked against the WSDL)
        for it in sorted(clean["items"], key=lambda i: "AccountType" in i):
            if "AccountType" in it:
                e = _el(je, "APARItems")
                for f in ("AccountType", "APARAccount", "FiscalYear", "AccountingDocument"):
                    _el(e, f, it[f])
                _el(e, "AccountingDocumentItem", int(it["AccountingDocumentItem"]))
            else:
                e = _el(je, "GLItems")
                _el(e, "GLAccount", it["GLAccount"], listID=a["chart_of_accounts"])
                for f in ("FiscalYear", "AccountingDocument"):
                    _el(e, f, it[f])
                _el(e, "AccountingDocumentItem", int(it["AccountingDocumentItem"]))
        return ET.tostring(env, encoding="utf-8", xml_declaration=True)

    def _xml_je(self, a, clean):
        h = clean["header"]
        env, root = self._envelope("JournalEntryBulkCreateRequest")
        self._header(root)
        msg = _el(root, "JournalEntryCreateRequest")
        self._header(msg)
        je = _el(msg, "JournalEntry")
        _el(je, "OriginalReferenceDocumentType", h["OriginalReferenceDocumentType"])
        _el(je, "BusinessTransactionType", h["BusinessTransactionType"])
        # element order follows the WSDL sequence (the schema is strict about it)
        for f in ("AccountingDocumentType", "DocumentHeaderText", "ReversalReason", "ReversalDate"):
            if h.get(f):
                _el(je, f, h[f])
        _el(je, "CreatedByUser", self.user)
        for f in ("CompanyCode", "DocumentDate", "PostingDate", "Reference1InDocumentHeader"):
            if h.get(f):
                _el(je, f, h[f])
        tag = {"gl": "Item", "debtor": "DebtorItem", "creditor": "CreditorItem", "tax": "ProductTaxItem"}
        order = list(tag)
        # item numbers follow the request order; the XML groups the lines by type as the WSDL requires
        numbered = sorted(enumerate(clean["items"], 1), key=lambda p: order.index(self._je_kind(p[1])))
        for n, it in numbered:
            kind = self._je_kind(it)
            e = _el(je, tag[kind])
            _el(e, "ReferenceDocumentItem", n)
            if kind == "creditor":
                _el(e, "Creditor", it["Creditor"])
            elif kind == "debtor":
                _el(e, "Debtor", it["Debtor"])
            elif kind == "tax":
                _el(e, "TaxCode", it["TaxCode"])
            else:
                _el(e, "GLAccount", it["GLAccount"], listID=a["chart_of_accounts"])
            _el(e, "AmountInTransactionCurrency", it["Amount"], currencyCode=it["Currency"])
            _el(e, "DebitCreditCode", it["DebitCreditCode"])
            if kind == "tax":
                _el(e, "TaxBaseAmountInTransCrcy", it["TaxBaseAmount"], currencyCode=it["Currency"])
                continue
            for f in ("DocumentItemText", "AssignmentReference"):
                if it.get(f):
                    _el(e, f, it[f])
            if kind == "gl" and it.get("TaxCode"):  # tax code on a G/L line: SAP derives the tax
                _el(_el(e, "Tax"), "TaxCode", it["TaxCode"])
        return ET.tostring(env, encoding="utf-8", xml_declaration=True)

    @staticmethod
    def _read_response(r):
        """Reads any SOAP reply generically: a fault, or a confirmation with a log. No fixed layout is assumed."""
        out = {"http": r.status_code, "messages": [], "document": "", "fiscal_year": "", "company_code": ""}
        try:
            root = ET.fromstring(r.content) if r.content.strip() else None
        except ET.ParseError:
            root = None
        if root is not None:
            for e in root.iter():
                n, t = _local(e.tag), (e.text or "").strip()
                if n == "AccountingDocument" and t and not out["document"]:
                    out["document"] = t
                elif n == "FiscalYear" and t and not out["fiscal_year"]:
                    out["fiscal_year"] = t
                elif n == "CompanyCode" and t and not out["company_code"]:
                    out["company_code"] = t
                elif n == "faultstring" and t:
                    out["messages"].append(("E", t))
                elif n == "Item" and any(_local(c.tag) == "Note" for c in e):  # a log item: severity and text
                    sev = next((c.text for c in e if _local(c.tag) == "SeverityCode"), "") or ""
                    note = next((c.text for c in e if _local(c.tag) == "Note"), "") or ""
                    out["messages"].append(({"1": "S", "2": "W", "3": "E"}.get(sev.strip(), "I"), note.strip()))
        if r.status_code >= 400 and not any(s == "E" for s, _ in out["messages"]):
            out["messages"].append(("E", f"SAP returned {r.status_code}"))
        return out
