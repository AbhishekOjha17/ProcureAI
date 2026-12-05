"""Route an uploaded document to the right extractor and return one result shape:

    {kind, summary, structure, facts, checks, warnings, how}

Kinds: mermaid, json, datasheet, drawing, image, schedule, table, text.
No LLM is needed for any of them; Gemini is only used (vision.py) to turn a diagram image into Mermaid.
"""
from __future__ import annotations

import csv
import io
import json
import re
from collections import Counter
from typing import Any

from app.docs import jsondoc, mermaid, vision
from app.integrations import sandbox as sbx

BIG_TABLE_ROWS = 200
MAX_PDF_PAGES = 15


# ------------------------------------------------------------------ detection
def detect_kind(data: bytes, filename: str) -> str:
    """Coarse kind from magic bytes, extension and content: pdf | image | xlsx | mermaid | json | csv | text."""
    name = (filename or "").lower()
    if data[:5] == b"%PDF-":
        return "pdf"
    if data[:4] == b"\x89PNG" or data[:3] == b"\xff\xd8\xff":
        return "image"
    if data[:2] == b"PK" and name.endswith((".xlsx", ".xlsm")):
        return "xlsx"
    try:
        text = data[:200_000].decode("utf-8-sig")
    except UnicodeDecodeError:
        return "binary"
    if name.endswith((".mmd", ".mermaid")) or mermaid.detect(text):
        return "mermaid"
    if name.endswith(".json") or text.lstrip()[:1] in "{[":
        try:
            json.loads(data.decode("utf-8-sig"))
            return "json"
        except ValueError:
            pass
    if name.endswith((".csv", ".tsv")) or (text.count(",") > 3 and text.count("\n") > 1):
        return "csv"
    return "text"


def _result(kind, summary, structure=None, facts=None, checks=None, warnings=None, how="") -> dict:
    return {"kind": kind, "summary": summary, "structure": structure or {}, "facts": facts or {},
            "checks": checks or [], "warnings": warnings or [], "how": how}


# ------------------------------------------------------------------ mermaid / diagrams
RATING = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(kVAr|kVA|MVA|kA|kV|A|V)\b")


def _ratings(parsed: dict) -> list[dict]:
    out = []
    for n in parsed.get("nodes", []):
        for m in RATING.finditer(n["label"]):
            out.append({"node": n["id"], "label": n["label"], "value": float(m.group(1).replace(",", "")), "unit": m.group(2)})
    return out


def from_mermaid(text: str, how: str = "parsed as Mermaid text with a rule-based parser (no LLM)") -> dict:
    p = mermaid.parse(text)
    if p["type"] == "gantt":
        cp = p["critical_path"]
        rows = p["schedule_rows"]
        facts = {"activities": len(rows), "project_days": cp.get("end"), "critical_path": cp.get("critical_path", [])}
        summary = f"Gantt with {len(rows)} activities"
        if cp["ok"]:
            summary += f"; critical path {' -> '.join(cp['critical_path'])} = {cp['end']} days"
        return _result("mermaid", summary, {"diagram": "gantt", "title": p["title"], "graph": {"nodes": p["nodes"], "edges": p["edges"]},
                                            "schedule_rows": rows, "critical_path": cp}, facts, p["checks"], p["warnings"], how)
    g = {k: p[k] for k in ("nodes", "edges", "subgraphs") if k in p}
    chk = {c["name"]: c for c in p["checks"]}
    facts = {"diagram": p["type"], "nodes": len(p["nodes"]), "edges": len(p["edges"]),
             "start_nodes": chk.get("start_nodes", {}).get("detail", []),
             "end_nodes": chk.get("end_nodes", {}).get("detail", []),
             "longest_path": chk.get("longest_path", {}).get("detail", []), "ratings": _ratings(p)}
    bad = [c["name"] for c in p["checks"] if not c["ok"]]
    summary = f"{p['type']} diagram: {len(p['nodes'])} nodes, {len(p['edges'])} connections" + (f"; problems: {', '.join(bad)}" if bad else "; no structural problems")
    return _result("mermaid", summary, {"diagram": p["type"], "direction": p.get("direction"), "graph": g}, facts, p["checks"], p["warnings"], how)


async def from_image(data: bytes) -> dict:
    if not vision.configured():
        return _result("image", "Diagram image; not read (vision is off).", warnings=["vision off: set GEMINI_API_KEY to turn a diagram image into Mermaid"],
                       how="no extraction done")
    v = await vision.image_to_mermaid(data)
    if not v["mermaid"]:
        return _result("image", "Diagram image; the vision model gave no usable answer.", warnings=[f"vision failed: {v['error']}"], how=f"vision call to {v.get('model')} failed")
    warn = ["This Mermaid came from a vision model reading the image. It is unverified: check it against the picture."]
    how = f"image sent to {v['provider']} ({v['model']}), which returned Mermaid text; then parsed by the rule-based Mermaid parser"
    try:
        r = from_mermaid(v["mermaid"], how)
    except ValueError:
        return _result("image", "Vision model answered, but not with Mermaid text.", {"vision_text": v["mermaid"][:2000]}, warnings=warn, how=how)
    r["kind"] = "image"
    r["summary"] = "From image (unverified): " + r["summary"]
    r["structure"]["mermaid_text"] = v["mermaid"]
    r["structure"]["source"] = "vision"
    r["warnings"] = warn + r["warnings"]
    return r


# ------------------------------------------------------------------ tables (CSV / XLSX) and schedules
def _read_csv(data: bytes) -> list[dict]:
    text = data.decode("utf-8-sig", errors="replace")
    dialect = csv.excel_tab if text.split("\n", 1)[0].count("\t") > text.split("\n", 1)[0].count(",") else csv.excel
    return [{(k or "").strip(): (v or "").strip() for k, v in r.items() if k is not None} for r in csv.DictReader(io.StringIO(text), dialect=dialect)]


def _read_xlsx(data: bytes) -> list[dict]:
    from openpyxl import load_workbook          # optional dependency
    ws = load_workbook(io.BytesIO(data), read_only=True, data_only=True).active
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        return []
    head = [str(h).strip() if h is not None else f"col{i}" for i, h in enumerate(rows[0])]
    return [{h: ("" if v is None else str(v).strip()) for h, v in zip(head, r)} for r in rows[1:] if any(v is not None for v in r)]


def _num(s) -> float | None:
    try:
        return float(str(s).replace(",", ""))
    except ValueError:
        return None


def profile_local(rows: list[dict]) -> dict:
    cols = []
    for name in (rows[0].keys() if rows else []):
        vals = [r.get(name, "") for r in rows]
        filled = [v for v in vals if v not in ("", None)]
        nums = [n for n in (_num(v) for v in filled) if n is not None]
        numeric = bool(filled) and len(nums) == len(filled)
        cols.append({"name": name, "type": "number" if numeric else "text", "non_null": len(filled), "unique": len(set(filled)),
                     "min": min(nums) if numeric else None, "max": max(nums) if numeric else None})
    return {"rows": len(rows), "columns": cols}


SANDBOX_SCRIPT = '''
import glob, json
import pandas as pd
f = glob.glob("/home/user/input/data.*")[0]
if f.endswith(".csv"):
    df = pd.read_csv(f)
elif f.endswith(".xlsx"):
    df = pd.read_excel(f)
else:
    d = json.load(open(f, encoding="utf-8-sig"))
    if isinstance(d, dict):
        d = next((v for v in d.values() if isinstance(v, list)), [d])
    df = pd.json_normalize(d)
cols = []
for c in df.columns:
    s = df[c]
    num = pd.api.types.is_numeric_dtype(s)
    cols.append({"name": str(c), "type": "number" if num else "text", "non_null": int(s.notna().sum()),
                 "unique": int(s.nunique()), "min": float(s.min()) if num and s.notna().any() else None,
                 "max": float(s.max()) if num and s.notna().any() else None})
json.dump({"rows": int(len(df)), "columns": cols}, open("/home/user/output/profile.json", "w"))
'''


async def profile_table(conn, data: bytes, ext: str, rows: list[dict], nrows: int, sandbox: bool) -> tuple[dict, str]:
    """Profile with E2B when the table is big (or sandbox is wanted and configured); otherwise, or if E2B fails, locally."""
    big = nrows > BIG_TABLE_ROWS
    note = ""
    if big or (sandbox and sbx.configured()):
        run = await sbx.run_python(SANDBOX_SCRIPT, files={f"data.{ext}": data}, timeout_s=60, conn=conn, skill_id="docs.understand")
        prof = run["outputs"].get("profile.json")
        if run["backend"] != "unavailable" and run["exit_code"] == 0 and isinstance(prof, dict):
            return prof, f"profiled with pandas inside the E2B sandbox ({nrows} rows)"
        note = "; sandbox was not available or failed, so it ran locally"
    return profile_local(rows), f"profiled locally with the standard library{note}"


HEAD_ALIASES = {
    "code": ("activity id", "activity code", "act id", "code", "id", "wbs", "task id", "sl no", "sr no"),
    "name": ("activity name", "activity", "task name", "task", "name", "description"),
    "duration": ("duration", "dur", "days", "original duration", "duration days", "duration (days)"),
    "preds": ("predecessors", "predecessor", "depends on", "depends_on", "dependency", "dependencies", "pred", "after"),
}


def _pick(head: list[str], field: str) -> str | None:
    low = {h.lower().strip(): h for h in head}
    for a in HEAD_ALIASES[field]:
        if a in low:
            return low[a]
    for h in head:                                    # looser: header contains the word
        if any(a in h.lower() for a in HEAD_ALIASES[field] if len(a) > 3):
            return h
    return None


def _dur(v) -> int | None:
    m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*([dw]?)", str(v).lower())
    if not m:
        return None
    n = float(m.group(1)) * (7 if m.group(2) == "w" else 1)
    return max(0, int(round(n)))


def schedule_from_rows(rows: list[dict]) -> tuple[list[dict], list[str]] | None:
    """If the table looks like a schedule (name + duration + predecessors), return (activity rows, warnings)."""
    if not rows:
        return None
    head = list(rows[0].keys())
    c_code, c_name, c_dur, c_pred = (_pick(head, f) for f in ("code", "name", "duration", "preds"))
    if not (c_dur and (c_name or c_code)):
        return None
    if c_name == c_code:
        c_name = None
    warnings: list[str] = []
    acts = []
    for i, r in enumerate(rows, 1):
        d = _dur(r.get(c_dur, ""))
        name = r.get(c_name, "") if c_name else ""
        code = (r.get(c_code, "") if c_code else "") or f"T{i}"
        if d is None:
            warnings.append(f"row {i} ({name or code}): no readable duration, skipped")
            continue
        acts.append({"code": code.strip(), "name": name or code, "duration_days": d,
                     "raw_preds": [p for p in re.split(r"[,;/\s]+", r.get(c_pred, "") if c_pred else "") if p]})
    by = {a["code"].lower(): a["code"] for a in acts}
    by.update({a["name"].lower(): a["code"] for a in acts})
    out = []
    for a in acts:
        deps = []
        for p in a.pop("raw_preds"):
            p = re.sub(r"(FS|SS|FF|SF)([+-]\d+d?)?$", "", p, flags=re.I)       # drop MS Project style link types
            if p.lower() in by:
                deps.append(by[p.lower()])
            elif p.isdigit() and 0 < int(p) <= len(acts):                     # row numbers as predecessors
                deps.append(acts[int(p) - 1]["code"])
            else:
                warnings.append(f"{a['code']}: unknown predecessor '{p}'")
        out.append({**a, "depends_on": deps})
    return (out, warnings) if out else None


def _schedule_result(kind, acts, warnings, how, extra_structure=None, profile=None) -> dict:
    cp = mermaid.critical_path(acts)
    facts = {"activities": len(acts), "project_days": cp.get("end"), "critical_path": cp.get("critical_path", [])}
    checks = [{"name": "cycles", "ok": cp["ok"], "detail": "no cycles" if cp["ok"] else cp["error"]}]
    summary = f"Schedule with {len(acts)} activities"
    if cp["ok"]:
        summary += f"; critical path {' -> '.join(cp['critical_path'])} = {cp['end']} days"
    st = {"schedule_rows": acts, "critical_path": cp, **(extra_structure or {})}
    if profile:
        st["profile"] = profile
    return _result(kind, summary, st, facts, checks, warnings, how)


async def from_table(conn, data: bytes, ext: str, sandbox: bool) -> dict:
    try:
        rows = _read_xlsx(data) if ext == "xlsx" else _read_csv(data)
    except ImportError:
        return _result("table", "Excel file not read.", warnings=["openpyxl is not installed on the server"], how="no extraction done")
    except Exception as e:  # noqa: BLE001
        return _result("table", "Table could not be read.", warnings=[f"read error: {type(e).__name__}"], how="no extraction done")
    prof, how = await profile_table(conn, data, ext, rows, len(rows), sandbox)
    sched = schedule_from_rows(rows)
    if sched:
        acts, warn = sched
        return _schedule_result("schedule", acts, warn, how + "; columns matched to activity / duration / predecessors", profile=prof)
    cols = [c["name"] for c in prof["columns"]]
    return _result("table", f"Table with {prof['rows']} rows and {len(cols)} columns ({', '.join(cols[:8])})",
                   {"profile": prof, "sample": rows[:5]}, {"rows": prof["rows"], "columns": cols}, how=how)


# ------------------------------------------------------------------ JSON
async def from_json(conn, data: bytes, sandbox: bool) -> dict:
    doc = json.loads(data.decode("utf-8-sig"))
    a = jsondoc.analyse(doc)
    nrows = sum(t["rows"] for t in a["schema"]["tables"])
    how = "schema inferred in Python"
    structure: dict[str, Any] = {"schema": a["schema"], "id_fields": a["id_fields"], "date_fields": a["date_fields"]}
    if nrows > BIG_TABLE_ROWS or (sandbox and sbx.configured() and nrows):
        flat: list[dict] = []        # the sandbox reads the file itself; local fallback has no rows to profile
        prof, how2 = await profile_table(conn, data, "json", flat, nrows, sandbox)
        structure["profile"] = prof
        how += "; " + how2
    boq, warnings, checks = a["boq"], [], []
    facts: dict[str, Any] = {"tables": a["schema"]["tables"], "fields": len(a["schema"]["fields"])}
    if boq:
        structure["rows"] = boq["rows"]
        structure["boq_paths"] = boq["paths"]
        structure["key_map"] = boq["key_map"]
        structure["anomalies"] = boq["anomalies"]
        total = sum((r["unit_price"] or 0) * r["qty"] for r in boq["rows"])
        facts.update({"boq_rows": len(boq["rows"]), "boq_total": round(total, 2)})
        checks.append({"name": "line_arithmetic", "ok": not boq["anomalies"],
                       "detail": "all lines check out" if not boq["anomalies"] else f"{len(boq['anomalies'])} problem(s): " + "; ".join(x["detail"] for x in boq["anomalies"][:5])})
        summary = f"BOQ / line-item list: {len(boq['rows'])} lines, {len(boq['anomalies'])} anomalies"
    else:
        summary = f"JSON with {len(a['schema']['fields'])} fields and {len(a['schema']['tables'])} table(s); no line items found"
        warnings.append("no list with description + quantity + rate keys found")
    return _result("json", summary, structure, facts, checks, warnings, how)


# ------------------------------------------------------------------ PDFs
def _norm_standard(text: str) -> list[str]:
    found = re.findall(r"\b(IEC|IS|EN|BS|IEEE|UL|ISO)\s*[-:]?\s*(\d{2,6}(?:[-–]\d+)*)", text)
    out = []
    for p, n in found:
        s = f"{p} {n.replace('–', '-')}"
        if s not in out:
            out.append(s)
    return out


def _first_num(s: str) -> float | None:
    m = re.search(r"\d[\d,]*(?:\.\d+)?", s)
    return float(m.group(0).replace(",", "")) if m else None


WORD_NUM = {"one": 1, "single": 1, "two": 2, "double": 2, "three": 3, "triple": 3, "four": 4}


def normalise_pair(key: str, value: str, facts: dict) -> None:
    """Put one key/value spec line into the fingerprint names (current_a, voltage_v, poles, ...)."""
    k, v = key.lower().strip(), value.strip()
    if any(w in k for w in ("breaking", "short circuit", "short-circuit", "icu", "ics", "withstand", "icw")):
        m = re.search(r"(\d+(?:\.\d+)?)\s*kA", v, re.I)
        if m:
            facts.setdefault("breaking_ka", float(m.group(1)))
    elif "current" in k or k in ("in", "rating"):
        m = re.search(r"(\d[\d,]*(?:\.\d+)?)\s*(kA|A)\b", v)
        if m:
            n = float(m.group(1).replace(",", ""))
            facts.setdefault("current_a", n * 1000 if m.group(2) == "kA" else n)
    elif "voltage" in k:
        m = re.search(r"(\d[\d,]*(?:\.\d+)?)\s*(kV|V)\b", v)
        if m:
            n = float(m.group(1).replace(",", ""))
            facts.setdefault("voltage_v", n * 1000 if m.group(2) == "kV" else n)
    elif "pole" in k:
        m = re.search(r"(\d)\s*(?:p\b|pole)?", v, re.I)
        w = next((n for t, n in WORD_NUM.items() if t in v.lower()), None)
        if m or w:
            facts.setdefault("poles", int(m.group(1)) if m else w)
    elif "frequency" in k:
        n = _first_num(v)
        if n:
            facts.setdefault("frequency_hz", n)
    elif "material" in k or "conductor" in k or "busbar" in k:
        facts.setdefault("material", v.lower())
    elif k.startswith("ip") or "protection" in k or "enclosure" in k:
        m = re.search(r"IP\s*(\d{2})", v, re.I)
        if m:
            facts.setdefault("ip_rating", "IP" + m.group(1))
    elif "standard" in k or "conform" in k or "complian" in k:
        facts.setdefault("standard", _norm_standard(v) or [v])
    elif "type" in k or "mounting" in k or "draw" in k:
        facts.setdefault("mounting", "draw-out" if re.search(r"draw[- ]?out|withdrawable", v, re.I) else v.lower())


def _pdf_pairs(pdf) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    skip_keys = {"parameter", "description", "specification", "item", "property", "characteristic"}
    for page in pdf.pages[:MAX_PDF_PAGES]:
        for table in page.extract_tables():
            for row in table:
                cells = [(c or "").replace("\n", " ").strip() for c in row]
                cells = [c for c in cells if c]
                if len(cells) >= 2 and cells[0].lower() not in skip_keys:
                    pairs.append((cells[0].rstrip(":").strip(), " ".join(cells[1:])))
        for line in (page.extract_text() or "").splitlines():
            m = re.match(r"^\s*([A-Za-z][^:|]{2,60}?)\s*:\s*(\S.*)$", line)
            if m:
                pairs.append((m.group(1).strip(), m.group(2).strip()))
    seen, out = set(), []
    for k, v in pairs:
        if (k.lower(), v) not in seen:
            seen.add((k.lower(), v))
            out.append((k, v))
    return out


TB_LABELS = [("drawing_no", r"(?:drawing|dwg)\.?\s*(?:no\.?|number|#)"), ("revision", r"rev(?:ision)?\.?"),
             ("title", r"(?:drawing\s+)?title"), ("scale", r"scale"), ("date", r"date"),
             ("drawn_by", r"drawn(?:\s*by)?"), ("checked_by", r"checked(?:\s*by)?")]
TB_RE = re.compile(r"\b(?:" + "|".join(f"(?P<{n}>{p})" for n, p in TB_LABELS) + r")\s*[:.\-]?\s*", re.I)
TAG_RE = re.compile(r"\b[A-Z]{2,5}-\d{1,4}[A-Z]?\b")
NOT_TAGS = {"IEC", "IS", "EN", "BS", "IP", "REV", "NO", "ISO", "DIN", "IEEE", "UL", "SH", "DWG"}


def _lines_from_words(words: list[dict]) -> list[str]:
    rows: dict[int, list[dict]] = {}
    for w in words:
        rows.setdefault(round(w["top"] / 4), []).append(w)
    return [" ".join(w["text"] for w in sorted(r, key=lambda w: w["x0"])) for _, r in sorted(rows.items())]


def _title_block(lines: list[str]) -> dict:
    out: dict[str, str] = {}
    for i, line in enumerate(lines):
        ms = list(TB_RE.finditer(line))
        for j, m in enumerate(ms):
            name = m.lastgroup
            end = ms[j + 1].start() if j + 1 < len(ms) else len(line)
            val = line[m.end():end].strip(" :-")
            if not val and i + 1 < len(lines) and not TB_RE.search(lines[i + 1]):
                val = lines[i + 1].strip()                      # label above value
            if val and name not in out:
                out[name] = val
    return out


def from_drawing_pages(pdf) -> tuple[dict, list[str]]:
    """Title block from the bottom-right area (by word coordinates) and equipment tags from all text."""
    warnings: list[str] = []
    tb: dict[str, str] = {}
    texts = []
    for pno, page in enumerate(pdf.pages[:MAX_PDF_PAGES]):
        words = page.extract_words()
        texts.append(" ".join(w["text"] for w in words))
        if pno:
            continue
        region = [w for w in words if w["x0"] > page.width * 0.5 and w["top"] > page.height * 0.7]
        tb = _title_block(_lines_from_words(region))
        if "drawing_no" not in tb:
            alt = _title_block(_lines_from_words(words))
            if "drawing_no" in alt:
                tb = alt
                warnings.append("title block was not in the bottom-right corner; read from the whole page")
    return tb, warnings


def drawing_tags(text: str, drawing_no: str = "") -> list[dict]:
    c = Counter(t for t in TAG_RE.findall(text) if t.split("-")[0] not in NOT_TAGS and t not in drawing_no)
    return [{"tag": t, "count": n} for t, n in sorted(c.items())]


def from_pdf(data: bytes) -> dict:
    import pdfplumber
    try:
        pdf = pdfplumber.open(io.BytesIO(data))
    except Exception as e:  # noqa: BLE001
        return _result("text", "PDF could not be opened.", warnings=[f"pdf error: {type(e).__name__}"], how="no extraction done")
    with pdf:
        tb, warnings = from_drawing_pages(pdf)
        fulltext = "\n".join((p.extract_text() or "") for p in pdf.pages[:MAX_PDF_PAGES])
        if "drawing_no" in tb:
            tags = drawing_tags(" ".join(p.extract_text() or "" for p in pdf.pages[:MAX_PDF_PAGES]), tb["drawing_no"])
            facts = {**tb, "tags": [t["tag"] for t in tags]}
            checks = [{"name": "drawing_no", "ok": True, "detail": tb["drawing_no"]},
                      {"name": "revision", "ok": "revision" in tb, "detail": tb.get("revision", "no revision found")}]
            return _result("drawing", f"Drawing {tb['drawing_no']}" + (f" rev {tb['revision']}" if "revision" in tb else "") + f"; {len(tags)} equipment tag(s)",
                           {"title_block": tb, "tags": tags}, facts, checks, warnings,
                           "pdfplumber words: title block read from the bottom-right area by coordinates; tags matched by pattern")
        pairs = _pdf_pairs(pdf)
    facts: dict[str, Any] = {}
    for k, v in pairs:
        normalise_pair(k, v, facts)
    # fall back to whole-text patterns for facts the key/value pass missed
    if "standard" not in facts and _norm_standard(fulltext):
        facts["standard"] = _norm_standard(fulltext)
    if "ip_rating" not in facts and (m := re.search(r"\bIP\s?(\d{2})\b", fulltext)):
        facts["ip_rating"] = "IP" + m.group(1)
    if "poles" not in facts and (m := re.search(r"\b(\d)\s*(?:poles?|P)\b", fulltext)):
        facts["poles"] = int(m.group(1))
    if len(pairs) >= 3 and facts:
        return _result("datasheet", f"Data sheet: {len(pairs)} spec lines, {len(facts)} normalised facts ({', '.join(facts)})",
                       {"pairs": [{"key": k, "value": v} for k, v in pairs]}, facts,
                       [{"name": "fingerprint", "ok": "current_a" in facts, "detail": "rated current found" if "current_a" in facts else "rated current not found"}],
                       warnings, "pdfplumber: key-value lines and tables, keys mapped to fingerprint names (current_a, voltage_v, poles, material, standard, ...)")
    return _result("text", f"PDF text, {len(fulltext)} characters; neither a drawing title block nor a spec table was found",
                   {"text": fulltext[:4000]}, {}, warnings=warnings + ["unknown PDF layout: plain text only"], how="pdfplumber text extraction")


# ------------------------------------------------------------------ entry point
async def understand(conn, data: bytes, filename: str, *, llm=None, sandbox: bool = True) -> dict:
    """Detect what the file is and extract its structure. Never raises for a bad file: warnings explain."""
    kind = detect_kind(data, filename)
    try:
        if kind == "mermaid":
            return from_mermaid(data.decode("utf-8-sig"))
        if kind == "json":
            return await from_json(conn, data, sandbox)
        if kind == "pdf":
            return from_pdf(data)
        if kind == "image":
            return await from_image(data)
        if kind in ("csv", "xlsx"):
            return await from_table(conn, data, "xlsx" if kind == "xlsx" else "csv", sandbox)
        if kind == "binary":
            return _result("text", "Unknown binary file.", warnings=["unknown file type: nothing extracted"], how="no extraction done")
        text = data.decode("utf-8-sig", errors="replace")
        return _result("text", f"Plain text, {len(text)} characters.", {"text": text[:4000]},
                       warnings=["unknown document type: plain text extraction only"], how="decoded as UTF-8 text")
    except Exception as e:  # noqa: BLE001  a broken file should give a warning, not a 500
        return _result(kind if kind != "binary" else "text", f"Could not understand this {kind} file.",
                       warnings=[f"extraction failed: {type(e).__name__}: {str(e)[:120]}"], how="extractor raised an error")
