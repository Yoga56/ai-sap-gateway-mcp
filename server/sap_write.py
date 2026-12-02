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


class WriteError(Exception):
    pass


class Writer:
    def __init__(self, cfg, transport=None, clock=time.monotonic):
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

    # --- input checks (trust boundary: the AI supplies this data) ---
    def _clean(self, kind, header, items):
        if kind not in self.w["actions"]:
            raise WriteError(f"Unknown action '{kind}'. Allowed: {sorted(self.w['actions'])}")
        a = self.w["actions"][kind]
        if not items or len(items) > a["max_items"]:
            raise WriteError(f"Between 1 and {a['max_items']} items are allowed")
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
        typed = f" type {h.get('Type', '(default)')}" if "Type" in a["header_map"] else ""  # no document type on e.g. a goods receipt
        lines = [f"{a.get('label', kind.upper())}{typed}: {h.get('Description', '')}".rstrip(": ")]
        totals = {}
        for i, it in enumerate(items, 1):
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
            head = f"CREATED in SAP: document {res.get('DocumentNumber', '?')}" if ok else "NOT created: SAP reported errors"
        else:
            head = "Validation passed. NOTHING was created yet." if ok else "Validation FAILED. Nothing was created."
        must = list(a.get("todo", []))
        if not created and ok:
            must.insert(0, "Check the summary. If it is what you want, call sap_create with action '" + kind + "' and exactly the same data; your client will ask you to confirm.")
        if not ok:
            must = ["Fix the SAP messages above, then run sap_validate again."]
        return {"ok": ok, "status": head, "will_be_or_was": self._summary(kind, clean), "sap_messages": msgs,
                "document_number": res.get("DocumentNumber", "") if created and ok else "", "be_aware": a.get("aware", []) if ok else [],
                "you_must": must, "requested_by": self.requested_by}

    # --- public ---
    def validate(self, kind, header, items):
        clean = self._clean(kind, header, items)
        res = self._post(self.w["actions"][kind]["validate"], self._body(kind, clean, "validate"))
        brief = self._brief(kind, clean, res, created=False)
        if brief["ok"]:
            self.validated[self._hash(clean)] = self.clock() + self.w.get("validation_window_s", 600)
        return brief

    def create(self, kind, header, items):
        clean = self._clean(kind, header, items)
        h = self._hash(clean)
        exp = self.validated.pop(h, None)  # popped: one validation allows one create
        if exp is None or exp < self.clock():
            raise WriteError(f"Not validated (or validation expired). Run sap_validate_pr with exactly the same data first; it is valid for {self.w.get('validation_window_s', 600)} s.")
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
