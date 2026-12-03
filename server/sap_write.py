"""Write tools (create purchase requisition) with a validate-then-create gate and a human-readable briefing.

Safety model (option A): sap_validate_pr never creates anything; sap_create_pr only runs for data that
passed validation in the last `validation_window_s` seconds, and the AI client asks the user to confirm it.
All limits, field allowlists and briefing texts come from the config `write` block.
"""
import hashlib
import json
import os
import time
from decimal import Decimal, InvalidOperation

import httpx

import sap_soap


class WriteError(Exception):
    pass


class Writer:
    def __init__(self, cfg, transport=None, clock=time.monotonic, reader=None, soap_transport=None, sleep=time.sleep):
        w = self.w = cfg["write"]
        self.clock = clock
        self.validated = {}  # payload hash -> expiry time
        self.token = None
        self.requested_by = os.environ.get(w.get("requested_by_env", "AI_SAP_REQUESTED_BY")) or os.environ.get("USER", "unknown")
        self.url = w["service_url"].rstrip("/")  # one HTTP service; the action is the ?mode= query parameter
        self.client = httpx.Client(
            auth=(os.environ[w["user_env"]], os.environ[w["password_env"]]),
            timeout=w.get("timeout_s", 30),
            headers={"Accept": "application/json"},
            transport=transport,
        )
        # SOAP actions (clearing, journal entry post) are called directly; they need the read client to check the open items
        self.soap = sap_soap.Soap(w, reader, soap_transport, sleep) if w.get("soap_base_url") or w.get("odata_base_url") else None

    def _is_soap(self, kind):
        return self.soap is not None and kind in self.soap.kinds()

    # --- input checks (trust boundary: the AI supplies this data) ---
    def _clean(self, kind, header, items):
        if kind not in self.w["actions"]:
            raise WriteError(f"Unknown action '{kind}'. Allowed: {sorted(self.w['actions'])}")
        a = self.w["actions"][kind]
        if a["max_items"] == 0:  # an action on an existing document (cancel): header fields only, no items
            if items:
                raise WriteError("This action takes header fields only, no items")
        elif (not items and not a.get("items_optional")) or len(items) > a["max_items"]:
            raise WriteError(f"Between {0 if a.get('items_optional') else 1} and {a['max_items']} items are allowed")
        sub_ok = set(a.get("sub_item_map", {}))
        bad = (set(header) - set(a["header_map"])) | {k for it in items for k in it if k not in a["item_map"] and not (k == "SubItems" and sub_ok)}
        bad |= {k for it in items for sub in it.get("SubItems", []) for k in sub if k not in sub_ok}
        if bad:
            raise WriteError(f"Fields not allowed: {sorted(bad)}. Allowed header: {sorted(a['header_map'])}, item: {sorted(a['item_map'])}"
                             + (f", SubItems: {sorted(sub_ok)}" if sub_ok else ""))
        return {"header": header, "items": items}

    @staticmethod
    def _hash(clean):
        return hashlib.sha256(json.dumps(clean, sort_keys=True).encode()).hexdigest()[:32]

    # --- HTTP ---
    def _post(self, path, body):
        for attempt in (0, 1):
            if self.token is None:
                self.token = self.client.get(self.url, headers={"x-csrf-token": "fetch"}).headers.get("x-csrf-token")
            try:
                r = self.client.post(self.url + path, json=body, headers={"x-csrf-token": self.token or ""})
            except httpx.HTTPError as e:
                raise WriteError(f"SAP not reachable: {type(e).__name__}") from None
            if r.status_code == 403 and attempt == 0:
                self.token = None  # token expired: fetch a new one once
                continue
            break
        if r.status_code >= 400:
            try:
                msg = r.json()["error"]["message"]
                msg = msg["value"] if isinstance(msg, dict) else msg
            except (ValueError, KeyError, TypeError):
                msg = ""
            raise WriteError(f"SAP returned {r.status_code}: {msg}")
        return r.json()

    # --- briefing ---
    def _summary(self, kind, clean):
        h, items = clean["header"], clean["items"]
        a = self.w["actions"][kind]
        if self._is_soap(kind):
            return self.soap.summary(kind, clean)
        typed = f" type {h.get('Type', '(default)')}" if "Type" in a["header_map"] else ""  # no document type on e.g. a goods receipt
        lines = [f"{a.get('label', kind.upper())}{typed}: {h.get('Description', '')}".rstrip(": ")]
        if not items:  # no items: show the header fields (which document is acted on)
            lines.append(", ".join(f"{k} {v}" for k, v in h.items()))
        totals = {}
        for i, it in enumerate(items, 1):
            # changes (items_optional) and invoices and the like: show the fields as sent
            if a.get("items_optional") or ("Material" not in it and "Text" not in it):
                lines.append(f"Item {i}: " + ", ".join(f"{k} {v}" for k, v in it.items()))
                continue
            lines.append(f"Item {i}: {it.get('Quantity', '?')} {it.get('BaseUnit', '')} of {it.get('Material') or it.get('Text', '?')}"
                         f" at plant {it.get('Plant', '?')}" + (f", price {it['Price']} {it.get('Currency', '')}" if "Price" in it else ""))
            try:  # shortcut: quantity x price, ignores a price unit other than 1; label says approx
                totals[it.get("Currency", "")] = totals.get(it.get("Currency", ""), Decimal(0)) + Decimal(str(it["Quantity"])) * Decimal(str(it["Price"]))
            except (KeyError, InvalidOperation):
                pass
        if totals:
            lines.append("Approx. total: " + ", ".join(f"{v} {c}".strip() for c, v in totals.items()))
        return lines

    def _brief(self, kind, clean, res, created):
        a = self.w["actions"][kind]
        msgs = [f"{m.get('Severity', '?')}: {m.get('Text', '')}" + (f" [{m['MsgId']} {m['MsgNo']}; {', '.join(v for v in (m.get('MsgV1'), m.get('MsgV2'), m.get('MsgV3'), m.get('MsgV4')) if v)}]" if m.get("MsgId") else "")
                for m in res.get("Messages", [])]
        ok = res.get("Status") != "ERROR" and not any(m.startswith("E") for m in msgs)
        if created:
            verb = "CHANGED" if a.get("items_optional") else "CREATED"
            head = f"{verb} in SAP: document {res.get('DocumentNumber', '?')}" if ok else "NOT created: SAP reported errors"
        else:
            head = "Validation passed. NOTHING was created yet." if ok else "Validation FAILED. Nothing was created."
        head = res.get("Head", head) if ok else head
        must = list(a.get("todo", []))
        if not created and ok:
            must.insert(0, "Check the summary. If it is what you want, call sap_create with action '" + kind + "' and exactly the same data; your client will ask you to confirm.")
        if not ok:
            must = ["Fix the SAP messages above, then run sap_validate again."]
        return {"ok": ok, "status": head, "will_be_or_was": self._summary(kind, clean), "sap_messages": msgs,
                "document_number": res.get("DocumentNumber", "") if created and ok else "", "be_aware": a.get("aware", []) if ok else [],
                "you_must": must, "requested_by": self.requested_by, **({"after_check": res["AfterCheck"]} if res.get("AfterCheck") else {})}

    # --- public ---
    def validate(self, kind, header, items):
        if self._is_soap(kind):
            return self._soap_validate(kind, header, items)
        clean = self._clean(kind, header, items)
        res = self._post(self.w["actions"][kind]["validate"], self._body(kind, clean, "validate"))
        brief = self._brief(kind, clean, res, created=False)
        if brief["ok"]:
            self.validated[self._hash(clean)] = self.clock() + self.w.get("validation_window_s", 600)
        return brief

    def create(self, kind, header, items):
        if self._is_soap(kind):
            return self._soap_create(kind, header, items)
        clean = self._clean(kind, header, items)
        h = self._hash(clean)
        exp = self.validated.pop(h, None)  # popped: one validation allows one create
        if exp is None or exp < self.clock():
            raise WriteError(f"Not validated (or validation expired). Run sap_validate with exactly the same data first; it is valid for {self.w.get('validation_window_s', 600)} s.")
        res = self._post(self.w["actions"][kind]["create"], self._body(kind, clean, h))
        return self._brief(kind, clean, res, created=True)

    def _body(self, kind, clean, idem):
        """SAP side takes the real field names as name/value pairs; the friendly names map to them through the config."""
        a = self.w["actions"][kind]
        pairs = lambda d, m: [{"Name": m[k], "Value": str(v)} for k, v in d.items()]
        items = [{"Fields": pairs({k: v for k, v in it.items() if k != "SubItems"}, a["item_map"]),
                  "Children": [{"Fields": pairs(sub, a["sub_item_map"])} for sub in it.get("SubItems", [])]} for it in clean["items"]]
        return {"RequestedBy": self.requested_by, "IdempotencyKey": idem, "Action": kind.upper(),
                "Header": pairs(clean["header"], a["header_map"]), "Items": items}

    # --- SOAP actions: same gate (validate first, same data, within the window), different transport ---
    def _soap_clean(self, kind, header, items):
        try:
            return self.soap.clean(kind, header, items)
        except sap_soap.SoapError as e:
            raise WriteError(str(e)) from None

    def _soap_res(self, msgs, **more):
        return {"Status": "ERROR" if any(s == "E" for s, _ in msgs) else "OK",
                "Messages": [{"Severity": s, "Text": t} for s, t in msgs], **more}

    def _soap_validate(self, kind, header, items):
        clean = self._soap_clean(kind, header, items)
        try:
            msgs = self.soap.check(kind, clean)
        except Exception as e:  # the read client can fail (not reachable, not enabled): say so, do not hide it
            raise WriteError(f"Could not check the items in SAP: {e}") from None
        brief = self._brief(kind, clean, self._soap_res(msgs), created=False)
        if brief["ok"]:
            self.validated[self._hash(clean)] = self.clock() + self.w.get("validation_window_s", 600)
        return brief

    def _soap_create(self, kind, header, items):
        clean = self._soap_clean(kind, header, items)
        exp = self.validated.pop(self._hash(clean), None)
        if exp is None or exp < self.clock():
            raise WriteError(f"Not validated (or validation expired). Run sap_validate with exactly the same data first; it is valid for {self.w.get('validation_window_s', 600)} s.")
        try:
            msgs = self.soap.check(kind, clean)  # the items may have changed since the validation
            if any(s == "E" for s, _ in msgs):
                return self._brief(kind, clean, self._soap_res(msgs), created=True)
            sent = self.soap.send(kind, clean)
        except sap_soap.SoapError as e:
            raise WriteError(str(e)) from None
        msgs = msgs + sent["messages"]
        ok = not any(s == "E" for s, _ in msgs)
        more = {}
        if ok and kind == "clear":
            more["Head"] = "SUBMITTED to SAP: clearing runs asynchronously, the result is checked below"
            more["AfterCheck"] = self._after_lines(self.soap.verify_after(kind, clean))
        if ok and self.w["actions"][kind].get("transport") == "odata":
            more["DocumentNumber"] = sent["document"] or "?"
            more["Head"] = f"DONE in SAP: {self.w['actions'][kind].get('label', kind)}, {self.w['actions'][kind].get('number_label', 'delivery')} {sent['document'] or '(no number in the answer, check in SAP)'}"
        if ok and kind == "je":
            more["DocumentNumber"] = sent["document"] or "?"
            more["Head"] = (f"POSTED in SAP: document {sent['document']} (company code {sent['company_code'] or clean['header']['CompanyCode']},"
                            f" fiscal year {sent['fiscal_year'] or '?'})") if sent["document"] else "SENT to SAP, but the answer has no document number: check in SAP"
        return self._brief(kind, clean, self._soap_res(msgs, **more), created=True)

    @staticmethod
    def _after_lines(states):
        out = []
        for i, st in enumerate(states, 1):
            s = st["state"]
            out.append(f"Item {i}: " + {"cleared": f"CLEARED by document {st.get('clearing_document')} on {st.get('clearing_date')}",
                                        "open": "still OPEN: SAP may still be processing; run sap_clear_check again in a minute",
                                        "not_found": "not found in SAP", "unchecked": "cannot be checked here"}[s])
        return out

    def clear_check(self, header, items):
        """Read-only: is each item of a clearing request cleared now? Does not need a validation."""
        if not self._is_soap("clear"):
            raise WriteError("Clearing is not enabled in the configuration")
        clean = self._soap_clean("clear", header, items)
        return {"items": self._after_lines(self.soap.verify("clear", clean))}
