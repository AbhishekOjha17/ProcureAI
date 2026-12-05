"""Understand a JSON document: infer a schema, find id/date fields, find a BOQ / line-item list and flag anomalies."""
from __future__ import annotations

import re
from typing import Any

# key aliases, matched on the key with everything except letters/digits removed
ALIASES = {
    "description": {"description", "desc", "item", "itemdescription", "itemname", "name", "particulars", "details", "material", "work"},
    "qty": {"qty", "quantity", "qnty", "nos", "count", "quantityrequired"},
    "rate": {"rate", "unitprice", "unitrate", "price", "rateinr", "priceinr", "unitpriceinr", "rateperunit", "ratepunit"},
    "unit": {"unit", "uom", "units", "unitofmeasure", "unitofmeasurement"},
    "amount": {"amount", "total", "linetotal", "amountinr", "totalinr", "value", "extended", "lineamount", "totalprice"},
    "code": {"code", "itemcode", "id", "slno", "sno", "srno", "no", "ref", "itemno", "sl"},
}
ID_KEY = re.compile(r"(^|_|-)(id|uuid|code|no|number|ref)$|^(id|uuid|code)$", re.I)
DATE_KEY = re.compile(r"date|_on$|_at$|deadline|due|valid", re.I)
DATE_VAL = re.compile(r"^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}.*)?$|^\d{2}[/-]\d{2}[/-]\d{4}$")
LABOUR_WORDS = ("labour", "labor", "installation", "erection", "testing", "commissioning", "supervision", "service", "cabling work")


def _norm(k: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(k).lower())


def _map_keys(keys) -> dict[str, str]:
    """Map our field names to the real key names in a dict."""
    found: dict[str, str] = {}
    for field, names in ALIASES.items():
        for k in keys:
            if _norm(k) in names and k not in found.values():
                found[field] = k
                break
    # looser match for rate / amount: any key that contains the word
    for field, word in (("rate", "rate"), ("rate", "price"), ("amount", "amount")):
        if field not in found:
            for k in keys:
                if word in _norm(k) and k not in found.values():
                    found[field] = k
                    break
    return found


def _type(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, int):
        return "integer"
    if isinstance(v, float):
        return "number"
    if isinstance(v, str):
        return "date" if DATE_VAL.match(v) else "string"
    return "array" if isinstance(v, list) else "object"


def infer_schema(doc: Any, max_paths: int = 200) -> dict:
    """Walk the document; per path: types seen, how often present (required) and an example."""
    paths: dict[str, dict] = {}
    tables: dict[str, int] = {}

    def add(path, v, parent_count_key):
        p = paths.setdefault(path, {"types": set(), "count": 0, "example": None})
        p["types"].add(_type(v))
        p["count"] += 1
        if p["example"] is None and not isinstance(v, (dict, list)):
            p["example"] = v

    def walk(v, path):
        if len(paths) > max_paths:
            return
        if isinstance(v, dict):
            for k, x in v.items():
                sub = f"{path}.{k}" if path else str(k)
                add(sub, x, path)
                walk(x, sub)
        elif isinstance(v, list):
            if v and all(isinstance(x, dict) for x in v):
                tables[path or "$"] = tables.get(path or "$", 0) + len(v)
            for x in v:
                walk(x, path + "[]")

    walk(doc, "")
    # a field is "required" when it appears as often as the most common sibling field in its table
    fields = []
    for path, p in sorted(paths.items()):
        parent = path.rsplit(".", 1)[0] if "." in path else ""
        siblings = [q["count"] for pp, q in paths.items() if (pp.rsplit(".", 1)[0] if "." in pp else "") == parent]
        fields.append({"path": path, "types": sorted(p["types"]), "required": p["count"] >= max(siblings), "example": p["example"]})
    return {"fields": fields, "tables": [{"path": k, "rows": n} for k, n in tables.items()]}


def find_special_fields(schema: dict) -> dict:
    ids, dates = [], []
    for f in schema["fields"]:
        leaf = re.sub(r"\[\]", "", f["path"]).rsplit(".", 1)[-1]
        if ID_KEY.search(leaf):
            ids.append(f["path"])
        if "date" in f["types"] or (DATE_KEY.search(leaf) and "string" in f["types"]):
            dates.append(f["path"])
    return {"id_fields": ids, "date_fields": dates}


def _num(v) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = re.sub(r"[^\d.\-]", "", str(v).replace(",", ""))
    try:
        return float(s)
    except ValueError:
        return None


def _lists_of_dicts(node: Any, trail: list[str], found: list):
    """Collect every list of dicts with the names of the sections above it."""
    if isinstance(node, dict):
        name = next((str(node[k]) for k in ("name", "title", "section", "heading") if isinstance(node.get(k), str)), None)
        for k, v in node.items():
            if isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
                found.append((trail + ([name] if name else []), k, v))
            _lists_of_dicts(v, trail + ([name] if name else []), found)
    elif isinstance(node, list):
        for x in node:
            _lists_of_dicts(x, trail, found)


def find_boq(doc: Any) -> dict | None:
    """Find line items (description + qty + rate under any key naming). Returns {rows, anomalies, path, key_map} or None."""
    found: list = []
    if isinstance(doc, list) and doc and all(isinstance(x, dict) for x in doc):
        found.append(([], "$", doc))
    _lists_of_dicts(doc, [], found)
    rows: list[dict] = []
    anomalies: list[dict] = []
    used: list[str] = []
    key_maps: dict[str, dict] = {}
    for trail, key, items in found:
        for it in items:
            km = _map_keys(list(it.keys()))
            if not ({"description", "qty"} <= km.keys() and ("rate" in km or "amount" in km)):
                continue
            where = "/".join(trail + [key])
            if where not in used:
                used.append(where)
                key_maps[where] = km
            n = len(rows) + 1
            desc = str(it.get(km["description"], "")).strip()
            qty = _num(it.get(km["qty"]))
            rate = _num(it.get(km["rate"])) if "rate" in km else None
            amount = _num(it.get(km["amount"])) if "amount" in km else None
            unit = str(it.get(km["unit"], "")).strip() if "unit" in km else ""
            section = trail[-1] if trail else ""
            kind = "labour" if any(w in (desc + " " + section).lower() for w in LABOUR_WORDS) else "equipment"
            code = str(it.get(km["code"])) if "code" in km and it.get(km["code"]) not in (None, "") else f"L-{n:02d}"
            rows.append({"code": code, "description": desc, "kind": kind, "qty": qty if qty is not None else 0.0,
                         "unit": unit or "no", "unit_price": rate, "amount": amount, "section": section, "page": 1})
            ref = f"{where}[{n}] {code}"
            if qty is None or rate is None and amount is None:
                anomalies.append({"row": n, "code": code, "issue": "missing_value", "detail": f"{ref}: qty or rate not a number"})
                continue
            if qty < 0 or (rate is not None and rate < 0) or (amount is not None and amount < 0):
                anomalies.append({"row": n, "code": code, "issue": "negative", "detail": f"{ref}: negative qty, rate or amount"})
            if not unit:
                anomalies.append({"row": n, "code": code, "issue": "missing_unit", "detail": f"{ref}: no unit of measure"})
            if rate is not None and amount is not None and abs(qty * rate - amount) > max(1.0, 0.01 * abs(amount)):
                anomalies.append({"row": n, "code": code, "issue": "amount_mismatch",
                                  "detail": f"{ref}: qty {qty:g} x rate {rate:g} = {qty * rate:g}, but amount is {amount:g}"})
    if not rows:
        return None
    return {"rows": rows, "anomalies": anomalies, "paths": used, "key_map": key_maps}


def analyse(doc: Any) -> dict:
    """Everything we say about a JSON document."""
    schema = infer_schema(doc)
    special = find_special_fields(schema)
    boq = find_boq(doc)
    return {"schema": schema, **special, "boq": boq}
