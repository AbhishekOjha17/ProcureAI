"""Link one item across systems that share no key: bid line -> PO -> goods receipt -> invoice, plus vendor emails.

Four layers, in order, and every link keeps its method and its reasons:
  1. exact keys     (PO number written on the document, GSTIN <-> vendor, email already tagged with a PO)
  2. spec fingerprint (amps, poles, material... a clash on any hard fact blocks the link)
  3. fuzzy text + supplier name
  4. meaning check by an LLM, only for leftovers between 0.55 and 0.8 (optional `judge`)
>= 0.85 auto, 0.6-0.85 needs_review, below that no link.  A quantity mismatch never blocks, it only adds a reason.
"""
from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from rapidfuzz import fuzz

from app.linking.fingerprint import compare, fingerprint, normalise

AUTO, REVIEW = 0.85, 0.6
Judge = Callable[[str, str], Awaitable[dict]]      # (text_a, text_b) -> {"verdict": same|different|unsure, "reason": str}

_PO_REF = re.compile(r"\bPO[-\s#:]*([0-9A-F]{6})\b", re.I)
_UNIT = {"no": "no", "nos": "no", "nos.": "no", "pcs": "no", "pc": "no", "m": "m", "mtr": "m", "mtrs": "m", "meter": "m", "metre": "m"}


def po_ref(po_id) -> str:
    return "PO-" + str(po_id).replace("-", "")[:6].upper()


def unit_of(u: str) -> str:
    return _UNIT.get((u or "").strip().lower(), (u or "").strip().lower())


@dataclass
class Match:
    conf: float = 0.0
    method: str = ""
    reasons: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    close: bool = False        # text and supplier are very close even though a hard fact differs


def supplier_score(rec_name: str, rec_gstin: str | None, vendor: dict) -> tuple[float, str | None, bool]:
    """(score 0..1, reason, gstin_mismatch)."""
    if rec_gstin:
        if vendor.get("gstin") and rec_gstin.strip().upper() == vendor["gstin"].upper():
            return 1.0, f"GSTIN {rec_gstin} matches vendor {vendor['name']} (exact key)", False
        return 0.0, f"GSTIN {rec_gstin} is not {vendor['name']}'s ({vendor.get('gstin') or 'none on file'})", True
    s = fuzz.token_set_ratio(normalise(rec_name), normalise(vendor["name"])) / 100
    return s, (f"supplier name '{rec_name}' ~ {vendor['name']} ({s:.0%})" if s >= 0.6 else f"supplier name '{rec_name}' differs from {vendor['name']}"), False


def qty_reason(qty, unit, po_qty, po_unit, noun: str) -> str | None:
    """Quantity never blocks a link; it only explains."""
    if qty is None or po_qty is None or unit_of(unit) != unit_of(po_unit):
        return None
    q, pq, u = float(qty), float(po_qty), unit_of(unit)
    if q < pq:
        return f"partial {noun}: {q:g} of {pq:g} {u}"
    if q > pq:
        return f"{noun} above PO quantity: {q:g} vs {pq:g} {u}"
    return f"quantity matches ({q:g} {u})"


def score_text(text: str, supplier: tuple[float, str | None, bool], target_text: str, target_ref: str | None = None) -> Match:
    """Layers 1-3 for one record against one target (PO item text or bid line text)."""
    sup, sup_reason, bad_gstin = supplier
    m = Match()
    ref = _PO_REF.search(text or "")
    clean = _PO_REF.sub(" ", text or "")
    fa, fb = fingerprint(clean), fingerprint(target_text)
    fps, why, conflicts = compare(fa, fb)
    fuzzy = fuzz.token_set_ratio(normalise(clean), normalise(target_text)) / 100
    m.reasons = list(why)
    if sup_reason:
        m.reasons.append(sup_reason)
    if conflicts:
        m.conflicts = conflicts
        m.conf = 0.3 if (fuzzy >= 0.85 and sup >= 0.8) else 0.15
        m.close = fuzzy >= 0.85 and sup >= 0.8
        m.method = "spec_fingerprint"
        return m
    if ref and target_ref and ref.group(1).upper() == target_ref[3:]:
        m.conf, m.method = 0.99, "exact_key:po_number"
        m.reasons.insert(0, f"PO number {target_ref} written on the document (exact key)")
    elif fps > 0:
        m.conf = 0.5 * fps + 0.3 * fuzzy + 0.2 * sup
        m.method = "spec_fingerprint+fuzzy" + ("+gstin" if sup == 1.0 and "GSTIN" in (sup_reason or "") else "")
        m.reasons.append(f"text similarity {fuzzy:.0%}")
    else:
        m.conf = min(0.75, 0.6 * fuzzy + 0.4 * sup)        # no hard facts in common: never auto
        m.method = "fuzzy_text"
        m.reasons.append(f"text similarity {fuzzy:.0%} (no hard specs in common)")
    if bad_gstin:
        m.conf = min(m.conf, 0.75)                          # wrong tax id: a person must look
    m.conf = round(m.conf, 2)
    return m


def status_for(conf: float) -> str | None:
    return "auto" if conf >= AUTO else "needs_review" if conf >= REVIEW else None


# ---------------------------------------------------------------- loading
async def _load(conn, org_id) -> dict:
    vendors = {r["id"]: dict(r) for r in await conn.fetch("SELECT id, name, short, gstin FROM vendors WHERE org_id=$1", org_id)}
    pos = [dict(r) for r in await conn.fetch(
        """SELECT p.id, p.item, p.vendor_id, p.package_id FROM purchase_orders p JOIN vendors v ON v.id=p.vendor_id
           WHERE v.org_id=$1 ORDER BY p.item""", org_id)]
    lines = [dict(r) for r in await conn.fetch(
        """SELECT bl.id, bl.item_code, bl.description, bl.qty, bl.unit, b.vendor_id, b.package_id
           FROM bid_lines bl JOIN bids b ON b.id=bl.bid_id JOIN vendors v ON v.id=b.vendor_id
           WHERE v.org_id=$1 AND bl.kind='equipment' ORDER BY bl.line_no""", org_id)]
    grns = [dict(r) for r in await conn.fetch("SELECT * FROM goods_receipts WHERE org_id=$1 ORDER BY received_on", org_id)]
    invs = [dict(r) for r in await conn.fetch("SELECT * FROM invoices WHERE org_id=$1 ORDER BY invoice_date", org_id)]
    msgs = [dict(r) for r in await conn.fetch(
        """SELECT m.id, m.vendor_id, m.po_id, m.direction, m.body, m.at FROM vendor_messages m JOIN vendors v ON v.id=m.vendor_id
           WHERE v.org_id=$1 ORDER BY m.at""", org_id)]
    return {"vendors": vendors, "pos": pos, "lines": lines, "grns": grns, "invs": invs, "msgs": msgs}


async def _maybe_judge(judge: Judge | None, m: Match, a: str, b: str) -> Match:
    """Layer 4: only for leftovers between 0.55 and 0.8, and never when a hard fact clashes."""
    if judge is None or m.conflicts or not (0.55 <= m.conf < 0.8):
        return m
    res = await judge(a, b)
    verdict, why = res.get("verdict", "unsure"), (res.get("reason") or "")[:200]
    if verdict == "same":
        m.conf, m.method = max(m.conf, 0.86) if "GSTIN is not" not in " ".join(m.reasons) else 0.75, m.method + "+llm_judge"
        m.reasons.append(f"meaning check: same item ({why})")
    elif verdict == "different":
        m.conf, m.method = 0.4, m.method + "+llm_judge"
        m.reasons.append(f"meaning check: different item ({why})")
    else:
        m.reasons.append("meaning check unsure; person to confirm")
    return m


# ---------------------------------------------------------------- link_all
async def link_all(conn, org_id, judge: Judge | None = None) -> dict:
    """Rebuild every link for the org. Keeps confirmed and rejected links; replaces auto / needs_review ones."""
    d = await _load(conn, org_id)
    keep = await conn.fetch("SELECT kind_a, id_a, kind_b, id_b, status FROM record_links WHERE org_id=$1 AND status IN ('confirmed','rejected')", org_id)
    rejected = {(r["id_a"], r["id_b"]) for r in keep if r["status"] == "rejected"}
    confirmed_b = {(r["kind_b"], r["id_b"]) for r in keep if r["status"] == "confirmed"}
    out: list[dict] = []          # links to store
    blocked: list[dict] = []
    unmatched: list[dict] = []
    po_qty: dict = {}             # po id -> (qty, unit) from its bid line

    def add(po, kind, rid, m: Match, st: str):
        if (po["id"], rid) in rejected or (kind, rid) in confirmed_b:
            return
        out.append({"a": po["id"], "kind": kind, "b": rid, "conf": m.conf, "method": m.method, "reasons": m.reasons, "status": st})

    # --- PO <-> awarded vendor's bid line
    for po in d["pos"]:
        v = d["vendors"][po["vendor_id"]]
        best = None
        for ln in d["lines"]:
            if ln["vendor_id"] != po["vendor_id"] or ln["package_id"] != po["package_id"]:
                continue
            m = score_text(ln["description"], (1.0, f"same vendor {v['name']}", False), po["item"])
            if not m.conflicts and (best is None or m.conf > best[1].conf):
                best = (ln, m)
        if best and status_for(best[1].conf):
            ln, m = best
            po_qty[po["id"]] = (ln["qty"], ln["unit"])
            m.reasons.append(f"bid line {ln['item_code']}: {float(ln['qty']):g} {ln['unit']}")
            add(po, "bid_line", ln["id"], m, status_for(m.conf))

    # --- PO <-> goods receipt / invoice
    for kind, recs in (("goods_receipt", d["grns"]), ("invoice", d["invs"])):
        for r in recs:
            text = r["description"] if kind == "goods_receipt" else r["line_description"]
            gstin = r.get("supplier_gstin")
            scored = []
            for po in d["pos"]:
                v = d["vendors"][po["vendor_id"]]
                m = score_text(text, supplier_score(r["supplier_text"], gstin, v), po["item"], po_ref(po["id"]))
                q = qty_reason(r["qty"], r["unit"], *(po_qty.get(po["id"]) or (None, None)), "delivery" if kind == "goods_receipt" else "invoice")
                if q and not m.conflicts:
                    m.reasons.append(q)
                scored.append((po, m))
            scored.sort(key=lambda x: -x[1].conf)
            po, m = scored[0]
            if not m.conflicts:
                m = await _maybe_judge(judge, m, text, po["item"])
            st = status_for(m.conf)
            if m.conflicts and m.close:
                st = "needs_review"
            if st is None or (m.conflicts and not m.close):
                blocked_hit = _best_block(text, r, d, kind)
                (blocked if blocked_hit else unmatched).append(blocked_hit or {"kind": kind, "id": r["id"], "text": text})
                continue
            if len(scored) > 1 and scored[1][1].conf >= REVIEW and m.conf - scored[1][1].conf < 0.05 and st == "auto":
                st = "needs_review"
                m.reasons.append(f"also close to PO for '{scored[1][0]['item']}'")
            add(po, kind, r["id"], m, st)

    # --- PO <-> vendor emails
    for msg in d["msgs"]:
        if msg["direction"] != "in" and msg["po_id"] is None:
            continue
        if msg["po_id"]:
            po = next((p for p in d["pos"] if p["id"] == msg["po_id"]), None)
            if po:
                add(po, "vendor_message", msg["id"], Match(0.99, "exact_key:thread_po_id", ["email already tagged with this PO (thread id)"]), "auto")
            continue
        cands = []
        for po in d["pos"]:
            if po["vendor_id"] != msg["vendor_id"]:
                continue
            v = d["vendors"][po["vendor_id"]]
            m = score_text(msg["body"], (1.0, f"sent by {v['name']} (vendor id)", False), po["item"], po_ref(po["id"]))
            if "fuzzy_text" not in m.method and not m.conflicts:      # an email with no specs in common proves nothing
                cands.append((po, m))
        if cands:
            po, m = max(cands, key=lambda x: x[1].conf)
            m = await _maybe_judge(judge, m, msg["body"], po["item"])
            if status_for(m.conf):
                add(po, "vendor_message", msg["id"], m, status_for(m.conf))

    async with conn.transaction():
        await conn.execute("DELETE FROM record_links WHERE org_id=$1 AND status IN ('auto','needs_review')", org_id)
        for l in out:
            await conn.execute(
                """INSERT INTO record_links (org_id, kind_a, id_a, kind_b, id_b, confidence, method, reasons, status)
                   VALUES ($1,'purchase_order',$2,$3,$4,$5,$6,$7,$8) ON CONFLICT (org_id, kind_a, id_a, kind_b, id_b) DO NOTHING""",
                org_id, l["a"], l["kind"], l["b"], l["conf"], l["method"], l["reasons"], l["status"])
    counts = {"auto": 0, "needs_review": 0}
    for l in out:
        counts[l["status"]] += 1
    counts["confirmed"] = sum(1 for r in keep if r["status"] == "confirmed")
    counts["rejected"] = sum(1 for r in keep if r["status"] == "rejected")
    return {"counts": counts, "links": len(out), "blocked": blocked, "unmatched": unmatched}


def _best_block(text: str, rec: dict, d: dict, kind: str) -> dict | None:
    """The target this record was most like, if a hard-fact clash is what stopped the link (e.g. 3P vs 4P)."""
    fa = fingerprint(_PO_REF.sub(" ", text))
    best = None
    seen = set()
    targets = [("PO item", p["item"], p["id"]) for p in d["pos"]] + [("bid line", l["description"], l["id"]) for l in d["lines"]]
    for what, t, tid in targets:
        if t in seen:
            continue
        seen.add(t)
        _, matched, conflicts = compare(fa, fingerprint(t))
        if not conflicts and len(matched) >= 2:
            return None                       # it does match something else: just not an open order
        if conflicts and matched and (best is None or len(matched) > best[0]):
            best = (len(matched), what, t, tid, conflicts)
    if not best:
        return None
    _, what, t, tid, conflicts = best
    short = re.sub(r"\s+", " ", text)[:60]
    return {"kind": kind, "id": rec["id"], "text": text, "against": f"{what} '{t}'", "conflicts": conflicts,
            "summary": f"'{short}' blocked vs {what} '{t}': {'; '.join(conflicts)}"}


# ---------------------------------------------------------------- trail
def _num(x):
    return float(x) if x is not None else None


async def _record(conn, kind: str, rid) -> dict | None:
    """The linked record, or None when it no longer exists (record_links has no foreign key: links are polymorphic)."""
    if kind == "bid_line":
        r = await conn.fetchrow("""SELECT bl.id, bl.item_code, bl.description, bl.qty, bl.unit, bl.unit_price, v.name vendor
                                   FROM bid_lines bl JOIN bids b ON b.id=bl.bid_id JOIN vendors v ON v.id=b.vendor_id WHERE bl.id=$1""", rid)
        return r and {"ref": f"bid_lines:{rid}", "title": f"{r['item_code']} {r['description']}", "qty": _num(r["qty"]) or 0, "unit": r["unit"],
                      "unit_price": _num(r["unit_price"]), "supplier": r["vendor"]}
    if kind == "goods_receipt":
        r = await conn.fetchrow("SELECT * FROM goods_receipts WHERE id=$1", rid)
        return r and {"ref": f"goods_receipts:{rid}", "title": f"{r['grn_no']}: {r['description']}", "qty": _num(r["qty"]) or 0, "unit": r["unit"],
                      "date": str(r["received_on"]), "supplier": r["supplier_text"]}
    if kind == "invoice":
        r = await conn.fetchrow("SELECT * FROM invoices WHERE id=$1", rid)
        return r and {"ref": f"invoices:{rid}", "title": f"{r['invoice_no']}: {r['line_description']}", "qty": _num(r["qty"]) or 0, "unit": r["unit"],
                      "date": str(r["invoice_date"]), "amount_inr": _num(r["amount_inr"]), "supplier": r["supplier_text"], "gstin": r["supplier_gstin"]}
    r = await conn.fetchrow("SELECT * FROM vendor_messages WHERE id=$1", rid)
    return r and {"ref": f"vendor_messages:{rid}", "title": (r["body"] or "")[:90],
                  "date": str(r["at"].date()) if r["at"] else "", "direction": r["direction"]}


def _reasons(v) -> list:
    return json.loads(v) if isinstance(v, str) else list(v or [])


ORDER = ["bid_line", "goods_receipt", "invoice", "vendor_message"]


async def trail(conn, po_id) -> dict:
    """The chain for one PO: bid line -> PO -> goods receipts -> invoices -> emails, with confidence and reasons per hop."""
    po_id = uuid.UUID(str(po_id))
    po = await conn.fetchrow("""SELECT p.id, p.item, p.amount_inr, v.name vendor FROM purchase_orders p JOIN vendors v ON v.id=p.vendor_id WHERE p.id=$1""", po_id)
    if po is None:
        raise ValueError(f"PO {po_id} not found")
    rows = await conn.fetch("SELECT * FROM record_links WHERE kind_a='purchase_order' AND id_a=$1 AND status<>'rejected'", po_id)
    rows = sorted(rows, key=lambda r: (ORDER.index(r["kind_b"]), r["created_at"]))
    hops = []
    for r in rows:
        rec = await _record(conn, r["kind_b"], r["id_b"])
        if rec is None:          # the linked row was deleted (re-seed, re-upload, cleanup): skip the stale link
            continue
        hops.append({"link_id": str(r["id"]), "stage": r["kind_b"], "record": rec,
                     "confidence": float(r["confidence"]), "method": r["method"], "reasons": _reasons(r["reasons"]), "status": r["status"]})
    stages = {h["stage"] for h in hops}
    qty = lambda st: sum(h["record"].get("qty", 0) for h in hops if h["stage"] == st and h["status"] != "needs_review")
    ordered = next((h["record"]["qty"] for h in hops if h["stage"] == "bid_line"), None)
    return {"po": {"id": str(po["id"]), "ref": po_ref(po["id"]), "item": po["item"], "vendor": po["vendor"], "amount_inr": float(po["amount_inr"])},
            "chain": hops, "ordered_qty": ordered, "received_qty": qty("goods_receipt"), "invoiced_qty": qty("invoice"),
            "missing": [s for s in ("bid_line", "goods_receipt", "invoice") if s not in stages],
            "needs_review": sum(1 for h in hops if h["status"] == "needs_review")}


async def set_status(conn, org_id, link_id, status: str) -> dict | None:
    """Person decision on one link (confirm or reject). Returns the row, or None if it does not exist."""
    r = await conn.fetchrow("UPDATE record_links SET status=$3 WHERE id=$1 AND org_id=$2 RETURNING id, id_a, kind_b, id_b, status",
                            uuid.UUID(str(link_id)), org_id, status)
    return dict(r) if r else None


async def review_queue(conn, org_id) -> list[dict]:
    rows = await conn.fetch("SELECT * FROM record_links WHERE org_id=$1 AND status='needs_review' ORDER BY confidence DESC", org_id)
    out = []
    for r in rows:
        po = await conn.fetchrow("SELECT item FROM purchase_orders WHERE id=$1", r["id_a"])
        rec = await _record(conn, r["kind_b"], r["id_b"])
        if po is None or rec is None:
            continue
        out.append({"link_id": str(r["id"]), "po_id": str(r["id_a"]), "po_item": po["item"], "stage": r["kind_b"],
                    "record": rec, "confidence": float(r["confidence"]),
                    "method": r["method"], "reasons": _reasons(r["reasons"])})
    return out
