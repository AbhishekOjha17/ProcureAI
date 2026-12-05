"""Read line items from ANY bid PDF, not just our demo format.

Order of attempts (cheapest first):
  1. our "CODE | desc | qty | unit | price | amount" rows   (bidparse.parse)
  2. real tables in the PDF                                  (pdfplumber.extract_tables)
  3. the LLM reads the text and returns JSON line items      (only if 1 and 2 found < 3 lines)
Then every line is matched to the package's item codes by description, so Cartel Lens can compare
the same items across vendors even when each vendor numbers them differently.
"""
from __future__ import annotations

import io
import json
import re

import pdfplumber
from rapidfuzz import fuzz

from app.skills.auditor import bidparse

LABOUR_WORDS = re.compile(r"install|erect|labou?r|testing|commission|laying|terminat|supervis|training|scaffold|housekeep|unload|wiring", re.I)
NUM = re.compile(r"-?[\d,]+(?:\.\d+)?")


def _num(s) -> float | None:
    if s is None:
        return None
    m = NUM.search(str(s).replace("₹", ""))
    if not m:
        return None
    try:
        return float(m.group(0).replace(",", ""))
    except ValueError:
        return None


def _kind(desc: str) -> str:
    return "labour" if LABOUR_WORDS.search(desc) else "equipment"


def _cell_text(page, cells: list) -> str:
    """Text of a run of cells read straight from the page area, so words are never cut at a guessed column edge."""
    boxes = [c for c in cells if c]
    if not boxes:
        return ""
    x0, top = min(b[0] for b in boxes), min(b[1] for b in boxes)
    x1, bottom = max(b[2] for b in boxes), max(b[3] for b in boxes)
    return " ".join((page.crop((x0, top, x1, bottom)).extract_text() or "").split())


EXCLUDED_WORDS = re.compile(r"exclud|not quoted|not offered|n/?a\b|by others|nil", re.I)


HEADER_KEYS = ("desc", "particular", "item", "qty", "quantity", "unit", "uom", "rate", "price", "amount", "s.no", "sl", "no.")


def _word_grid(page) -> list[list[str]]:
    """Rows of cell texts for a table drawn WITHOUT lines: group words into lines by height,
    take column edges from the header labels (midpoint between labels), put each word in its column."""
    words = page.extract_words(x_tolerance=1.5, y_tolerance=2)
    lines: list[list[dict]] = []
    for w in sorted(words, key=lambda w: (round(w["top"]), w["x0"])):
        if lines and abs(lines[-1][0]["top"] - w["top"]) <= 3:
            lines[-1].append(w)
        else:
            lines.append([w])
    for hi, ln in enumerate(lines):
        text = " ".join(w["text"] for w in ln).lower()
        if not (("desc" in text or "item" in text or "particular" in text) and ("price" in text or "rate" in text)):
            continue
        # merge header words that sit close together into one label ("Unit price", "Description of item")
        labels: list[list[float]] = []
        for w in sorted(ln, key=lambda w: w["x0"]):
            if labels and w["x0"] - labels[-1][1] < 8:
                labels[-1][1] = w["x1"]; labels[-1][2] += " " + w["text"]
            else:
                labels.append([w["x0"], w["x1"], w["text"]])
        edges = [-1e9] + [(labels[i - 1][1] + labels[i][0]) / 2 for i in range(1, len(labels))] + [1e9]
        grid = [[lab[2] for lab in labels]]
        for row in lines[hi + 1:]:
            cells = [""] * len(labels)
            for w in sorted(row, key=lambda w: w["x0"]):
                mid = (w["x0"] + w["x1"]) / 2
                i = next(k for k in range(len(labels)) if edges[k] <= mid < edges[k + 1])
                cells[i] = (cells[i] + " " + w["text"]).strip()
            grid.append(cells)
        return grid
    return []


def _grids(page) -> list[list[list[str]]]:
    ruled = [t for t in page.find_tables() if len(t.rows) >= 2]
    if ruled:
        return [[[_cell_text(page, [c]) for c in r.cells] for r in t.rows] for t in ruled]
    g = _word_grid(page)
    return [g] if g else []


EXCLUDED_WORDS = re.compile(r"exclud|not quoted|not offered|n/?a\b|by others|nil", re.I)


def from_tables(pdf_bytes: bytes) -> list[dict]:
    """Find a table whose header has a description column and a price/rate column."""
    out: list[dict] = []
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        for pno, page in enumerate(pdf.pages, start=1):
            for texts in _grids(page):
                hi = next((i for i, row in enumerate(texts[:6]) if any(k in " ".join(row).lower() for k in ("desc", "rate", "price"))), None)
                if hi is None:
                    continue
                head = [h.lower() for h in texts[hi]]
                col = lambda *keys: next((i for i, h in enumerate(head) if any(k in h for k in keys)), None)  # noqa: E731
                d = col("desc", "particular")
                d = col("item") if d is None else d
                q, u, p = col("qty", "quantity"), col("unit", "uom"), col("rate", "unit price", "price")
                if u == p:
                    u = next((i for i, h in enumerate(head) if h.strip() in ("unit", "uom", "units")), None)
                if d is None or p is None:
                    continue
                nxt = min([c for c in (q, u, p) if c is not None and c > d], default=d + 1)
                for row in texts[hi + 1:]:
                    row = list(row)
                    if q is not None and q < len(row) and row[q]:      # long descriptions can spill under "Qty"
                        toks = row[q].split()
                        spill = [t for t in toks if not re.search(r"\d", t)]
                        if spill and any(re.search(r"\d", t) for t in toks):
                            row[q] = " ".join(t for t in toks if re.search(r"\d", t))
                            row[d] = (row[d] + " " + " ".join(spill)).strip()
                    desc = " ".join(x for x in row[d:nxt] if x)
                    desc = re.sub(r"^\s*\d+[.)]?\s+", "", desc).strip()          # drop "1." numbering
                    raw_price = row[p] if p < len(row) else ""
                    excluded = bool(EXCLUDED_WORDS.search(raw_price or ""))
                    price = None if excluded else _num(raw_price)
                    qty = _num(row[q]) if q is not None and q < len(row) else 1.0
                    if not desc or (price is None and not excluded) or qty is None:
                        continue                                                     # a note or a sentence, not a priced line
                    out.append({"code": f"L-{len(out) + 1:02d}", "description": desc, "qty": qty,
                                "unit": (row[u] or "no").strip() if u is not None and u < len(row) and row[u] else "no",
                                "unit_price": price, "page": pno})
    return out


async def from_llm(text: str, llm) -> list[dict]:
    """llm = SkillContext.llm (or any async fn with the same signature)."""
    res = await llm("extract_bid_lines", [
        {"role": "system", "content": "Extract the priced line items from a supplier's offer. Reply ONLY with a JSON list of "
                                      "{\"description\": str, \"qty\": number, \"unit\": str, \"unit_price\": number or null}. "
                                      "unit_price is null when the offer says the item is excluded. Do not invent items."},
        {"role": "user", "content": text[:6000]}], fallback="[]", max_tokens=1500)
    t = re.sub(r"^```(?:json)?|```$", "", res["text"].strip(), flags=re.M).strip()
    try:
        items = json.loads(t)
    except json.JSONDecodeError:
        return []
    out = []
    for i, it in enumerate(items if isinstance(items, list) else []):
        desc = str(it.get("description", "")).strip()
        if desc and desc.lower()[:25] in text.lower():          # keep only lines that really appear in the PDF
            out.append({"code": f"L-{i + 1:02d}", "description": desc, "qty": _num(it.get("qty")) or 1.0,
                        "unit": str(it.get("unit") or "no"), "unit_price": _num(it.get("unit_price")), "page": None})
    return out


def align_codes(lines: list[dict], reference: list[dict]) -> list[dict]:
    """Give each line the package's item code with the closest description (score >= 70), else keep its own."""
    used = set()
    for ln in lines:
        best, score = None, 0
        for ref in reference:
            if ref["code"] in used:
                continue
            s = fuzz.token_set_ratio(ln["description"].lower(), ref["description"].lower())
            if s > score:
                best, score = ref, s
        if best is not None and score >= 70:
            ln["code"] = best["code"]; used.add(best["code"])
        elif reference:
            ln["unmatched"] = True          # an item this package never asked for: kept, but left out of comparisons
        ln["kind"] = "labour" if ln["code"].startswith("LB") else _kind(ln["description"])
    return lines


async def extract_lines(pdf_bytes: bytes, *, reference: list[dict], llm=None) -> tuple[list[dict], str]:
    """Returns (lines, method) where method is format | table | llm | vision | none."""
    parsed = bidparse.parse(pdf_bytes)
    if len(parsed.lines) >= 3:
        return [{"code": l.code, "description": l.description, "qty": l.qty, "unit": l.unit, "unit_price": l.unit_price,
                 "page": l.page, "kind": l.kind} for l in parsed.lines], "format"
    lines = from_tables(pdf_bytes)
    method = "table"
    if len(lines) < 3 and llm is not None:
        lines, method = await from_llm(parsed.text, llm), "llm"
    if len(lines) < 3:                  # scanned or image-only PDF: let Gemini read the pages (marked "vision")
        from app.docs.vision import configured as vision_on, pdf_bid_lines
        if vision_on():
            v = await pdf_bid_lines(pdf_bytes)
            if len(v["lines"]) >= len(lines):
                lines, method = v["lines"], "vision"
    if not lines:
        return [], "none"
    return align_codes(lines, reference), method


def is_pdf(data: bytes) -> bool:
    return data[:5] == b"%PDF-"
