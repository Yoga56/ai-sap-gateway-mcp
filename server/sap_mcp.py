"""MCP server: read-only logistics tools over the ZAI OData V4 service on SAP S/4HANA Cloud Public Edition.

All behavior comes from the config file (path in AI_SAP_CONFIG). Credentials come from the
environment variables named in the config, never from files.
"""
import json
import os
import pathlib
import tempfile
import re

import httpx
from mcp.server.fastmcp import FastMCP

NAME_LIST = re.compile(r"^[A-Za-z0-9_]+(,[A-Za-z0-9_]+)*$")
ORDERBY = re.compile(r"^[A-Za-z0-9_]+( (asc|desc))?(,[A-Za-z0-9_]+( (asc|desc))?)*$")

# Standard SAP code lists (not read from the tenant). A field or code not listed here gets no meaning.
PROCESS = {"": "Not relevant", "A": "Not yet processed", "B": "Partially processed", "C": "Completely processed"}
CREDIT = {"": "No credit check or not relevant", "A": "Checked and approved", "B": "Checked and not approved (blocked)",
          "C": "Not approved, partially released", "D": "Released by a credit approver"}
STATUS_MEANINGS = {
    **dict.fromkeys((
        "OverallSDProcessStatus", "SDProcessStatus", "OverallDeliveryStatus", "DeliveryStatus",
        "OverallGoodsMovementStatus", "GoodsMovementStatus", "OverallPickingStatus", "PickingStatus",
        "OverallPackingStatus", "PackingStatus", "OverallDelivReltdBillgStatus", "DeliveryRelatedBillingStatus",
    ), PROCESS),
    **dict.fromkeys(("TotalCreditCheckStatus", "CentralCreditCheckStatus"), CREDIT),
}


class SapError(Exception):
    pass


class Sap:
    def __init__(self, cfg, transport=None):
        self.entities = cfg["entities"]
        self.default_top = cfg.get("default_top", 20)
        self.max_filter_len = cfg.get("max_filter_length", 500)
        self.save_max_rows = cfg.get("save_max_rows", 5000)
        self.save_dir = pathlib.Path(cfg.get("save_dir") or pathlib.Path(__file__).resolve().parent.parent / "reports" / "data")
        self.mask = frozenset(cfg.get("mask_fields", []))  # set lookup, not list scan per row
        self.client = httpx.Client(
            base_url=cfg["service_url"].rstrip("/") + "/",
            auth=(os.environ[cfg["user_env"]], os.environ[cfg["password_env"]]),
            timeout=cfg.get("timeout_s", 30),
            headers={"Accept": "application/json"},
            transport=transport,
        )

    @staticmethod
    def _url(entity, ent):
        """Own service by default; an entity can name another service (hub API) with service_url and entity_set."""
        return ent["service_url"].rstrip("/") + "/" + ent.get("entity_set", entity) if ent.get("service_url") else entity

    def list_entities(self):
        return {n: {"keys": e.get("keys", []), "max_top": e["max_top"], **({"default_fields": e["select"]} if "select" in e else {})}
                for n, e in self.entities.items()}

    def read(self, entity, filter=None, select=None, orderby=None, top=None, skip=0):
        ent = self.entities.get(entity)
        if ent is None:
            raise SapError(f"Entity '{entity}' is not enabled. Enabled: {sorted(self.entities)}")
        # no select: the configured default fields; "*": every field
        select = None if select == "*" else select or ent.get("select")
        if select and not NAME_LIST.match(select):
            raise SapError("select must be comma separated field names")
        if orderby and not ORDERBY.match(orderby):
            raise SapError("orderby must be 'Field [asc|desc]' comma separated")
        if filter and len(filter) > self.max_filter_len:
            raise SapError("filter too long")
        n = max(1, min(top or self.default_top, ent["max_top"]))
        params = {"$top": n + 1}  # one extra row tells us whether more exist; OData sends no nextLink for $top
        skip = max(0, skip or 0)
        if skip:
            params["$skip"] = skip
        # the keys break ties, so that pages do not overlap or miss rows
        order = orderby.split(",") if orderby else []
        used = {o.split(" ")[0] for o in order}
        orderby = ",".join(order + [k for k in ent.get("keys", []) if k not in used]) or None
        for k, v in (("$filter", filter), ("$select", select), ("$orderby", orderby)):
            if v:
                params[k] = v
        v2 = ent.get("v2", False)  # a hub OData V2 API (other service, other answer layout)
        if v2:
            params["$format"] = "json"
        try:
            r = self.client.get(self._url(entity, ent), params=params)
        except httpx.HTTPError as e:
            raise SapError(f"SAP not reachable: {type(e).__name__}") from None
        if r.status_code != 200:
            msg = ""
            try:
                msg = r.json()["error"]["message"]
                msg = msg["value"] if isinstance(msg, dict) else msg
            except (ValueError, KeyError, TypeError):
                pass
            raise SapError(f"SAP returned {r.status_code}: {msg}")
        body = r.json()
        got = (body.get("d", {}).get("results", []) if v2 else body.get("value", []))
        rows = [{k: v for k, v in row.items() if k not in self.mask and not k.startswith("@")}
                for row in got[:n]]
        out = {"count": len(rows), "has_more": len(got) > n or "@odata.nextLink" in body, "value": rows}
        if out["has_more"]:
            out["next_skip"] = skip + len(rows)
        meanings = {}  # beside the rows, so the SAP values stay untouched
        for row in rows:
            for k, v in row.items():
                if k in STATUS_MEANINGS and v in STATUS_MEANINGS[k]:
                    meanings.setdefault(k, {})[v] = STATUS_MEANINGS[k][v]
        if meanings:
            out["status_meanings"] = meanings
        return out

    def save(self, entity, filter=None, select=None, orderby=None, top=None, skip=0):
        """Read every page (up to save_max_rows) into one local JSON file, so rows never pass through the AI."""
        ent = self.entities.get(entity)
        rows, meanings, skip = [], {}, max(0, skip or 0)
        while True:
            out = self.read(entity, filter, select, orderby, ent["max_top"] if ent else None, skip + len(rows))
            rows += out["value"]
            for k, v in out.get("status_meanings", {}).items():
                meanings.setdefault(k, {}).update(v)
            if not out["has_more"] or not out["value"] or len(rows) >= self.save_max_rows:
                break
        self.save_dir.mkdir(parents=True, exist_ok=True)
        fd, path = tempfile.mkstemp(prefix=f"{entity}-", suffix=".json", dir=self.save_dir)  # unique, owner-only
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False)
        res = {"file": path, "count": len(rows), "has_more": out["has_more"], "fields": list(rows[0]) if rows else [],
               "sample": rows[:3]}
        if out["has_more"]:
            res["next_skip"] = skip + len(rows)
        if meanings:
            res["status_meanings"] = meanings
        return res


def _count(self, entity, filter=None):
    """Number of rows that match, without reading them ($count=true, $top=0)."""
    if entity not in self.entities:
        raise SapError(f"Entity '{entity}' is not enabled. Enabled: {sorted(self.entities)}")
    if self.entities[entity].get("v2"):
        raise SapError("Count is not available for this entity; read it with a filter instead")
    if filter and len(filter) > self.max_filter_len:
        raise SapError("filter too long")
    params = {"$count": "true", "$top": 0, **({"$filter": filter} if filter else {})}
    try:
        r = self.client.get(self._url(entity, self.entities[entity]), params=params)
    except httpx.HTTPError as e:
        raise SapError(f"SAP not reachable: {type(e).__name__}") from None
    if r.status_code != 200:
        raise SapError(f"SAP returned {r.status_code}")
    return {"count": r.json().get("@odata.count")}


Sap.count = _count


def build(cfg, transport=None, write_transport=None, soap_transport=None):
    sap = Sap(cfg, transport)
    mcp = FastMCP("sap-logistics-read")

    @mcp.tool()
    def sap_list_entities() -> dict:
        """List the SAP entities this server can read, with their keys and row cap."""
        return sap.list_entities()

    @mcp.tool()
    def sap_read(entity: str, filter: str = "", select: str = "", orderby: str = "", top: int = 0, skip: int = 0, save: bool = False) -> dict:
        """Read rows from an enabled SAP entity (OData V4). filter uses OData syntax,
        e.g. "PurchaseOrder eq '4500000001'". Use sap_list_entities first.
        Without select you get the entity's default_fields; select="*" returns every field. When the answer has
        next_skip, call again with the same arguments and skip=next_skip to get the next page.
        Filters on amount or quantity fields are rejected by SAP (orderby on them works).
        For more than a few dozen rows, or to compute totals with a script, use save=true: all pages are written
        to one local JSON file (a list of rows; top is ignored) and you get its path, the fields and 3 sample rows.
        status_meanings, when present, explains the status codes in the rows; do not guess codes it omits."""
        try:
            fn = sap.save if save else sap.read
            return fn(entity, filter or None, select or None, orderby or None, top or None, skip)
        except SapError as e:
            return {"error": str(e)}

    @mcp.tool()
    def sap_count(entity: str, filter: str = "") -> dict:
        """Count the rows of an enabled SAP entity that match a filter, without reading them. Use it to size a
        read before paging, e.g. to know if the row cap would hide rows."""
        try:
            return sap.count(entity, filter or None)
        except SapError as e:
            return {"error": str(e)}

    if "write" in cfg:  # write tools exist only when the config enables them
        import sap_write
        writer = sap_write.Writer(cfg, write_transport, reader=sap, soap_transport=soap_transport)

        def run(fn, action, header, items):
            try:
                return fn(action.lower(), header, items)
            except sap_write.WriteError as e:
                return {"error": str(e)}

        @mcp.tool()
        def sap_validate(action: str, items: list[dict] | None = None, header: dict | None = None) -> dict:
            """Dry run of a document (action 'pr' purchase requisition, 'po' purchase order, 'gm' goods movement: goods receipt for a PO (movement 101), issue, scrap, transfer, 'cancel' cancel a material document, 'reverseje' reverse a journal entry (both: header fields only, no items), 'clear' clear open vendor items, 'je' post a G/L journal entry, 'crcheck' repeat the credit check and 'crrelease' release the credit block of a sales document (header SalesDocument, no items)). SAP checks the data and
            NOTHING is created. Returns a briefing: what would be created, SAP messages, what the user must be aware of
            and what the user must do. Show the briefing to the user in plain words. header and items use the field
            names of the config write.actions.<action> (header_map, item_map); an item may have SubItems
            (for a PR: cost center and G/L account lines)."""
            return run(writer.validate, action, header or {}, items or [])

        @mcp.tool()
        def sap_clear_check(items: list[dict], header: dict | None = None) -> dict:
            """Read-only: is each item of a clearing request cleared now? Use the same header and items as for action 'clear'.
            Clearing runs asynchronously in SAP, so call this after sap_create to confirm the items are cleared."""
            try:
                return writer.clear_check(header or {}, items)
            except sap_write.WriteError as e:
                return {"error": str(e)}

        @mcp.tool()
        def sap_create(action: str, items: list[dict] | None = None, header: dict | None = None) -> dict:
            """CREATES A REAL document in SAP. Only call it after sap_validate passed with exactly the same data and
            the user has seen the briefing. The client asks the user to confirm this call. Afterwards tell the user
            the document number, what to be aware of and what to do next."""
            return run(writer.create, action, header or {}, items or [])

    return mcp, sap


if __name__ == "__main__":
    with open(os.environ.get("AI_SAP_CONFIG", "config.json")) as f:
        build(json.load(f))[0].run()
