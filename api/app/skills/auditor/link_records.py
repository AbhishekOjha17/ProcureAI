"""records.link: one trail per item across systems that never shared a key (bid line -> PO -> goods receipt -> invoice -> emails)."""
from __future__ import annotations

import json
import re

from pydantic import BaseModel, Field

from app.harness.core import Envelope, SkillContext, Source, skill
from app.linking import engine


class LinkIn(BaseModel):
    po_id: str | None = Field(default=None, description="Only show the trail of this purchase order (uuid). Empty = all open POs.")


def _parse_verdict(text: str) -> dict:
    """Defensive JSON parse of the judge answer; anything odd means 'unsure'."""
    t = re.sub(r"^```(?:json)?|```$", "", (text or "").strip(), flags=re.M).strip()
    try:
        d = json.loads(t)
        v = str(d.get("verdict", "")).lower()
        if v in ("same", "different", "unsure"):
            return {"verdict": v, "reason": str(d.get("reason", ""))[:200]}
    except (ValueError, AttributeError):
        pass
    return {"verdict": "unsure", "reason": "judge answer could not be read"}


def make_judge(ctx: SkillContext) -> engine.Judge:
    async def judge(a: str, b: str) -> dict:
        msg = ("Two procurement records, written by different systems. Are they the same physical item? "
               'Answer JSON only: {"verdict": "same"|"different"|"unsure", "reason": "one short line"}.\n'
               f"Record 1: {a}\nRecord 2: {b}")
        res = await ctx.llm("link_judge", [{"role": "user", "content": msg}], fallback='{"verdict":"unsure","reason":"no model available"}', max_tokens=120)
        if res.get("fallback_used"):
            return {"verdict": "unsure", "reason": "no model available"}
        return _parse_verdict(res.get("text", ""))
    return judge


@skill(id="records.link", input=LinkIn, label="synthetic", handoff_below=0.0,
       description="Follow one item across systems that never shared a key: bid line, purchase order, goods receipt, invoice and vendor emails. "
                   "Uses exact keys (PO number, GSTIN), a spec fingerprint (amps, poles, material), fuzzy text, then an LLM meaning check for leftovers. "
                   "Different specs (3P vs 4P, Al vs Cu) are never linked; uncertain links go to a person.")
async def records_link(ctx: SkillContext, inp: LinkIn) -> Envelope:
    org_id = await ctx.conn.fetchval("SELECT org_id FROM vendors LIMIT 1")
    if org_id is None:
        return Envelope(result={"configured": False}, confidence=0, needs_human=True, reason="no vendors in the database", meta={"label": "synthetic"})
    async with ctx.tracer.span("auditor", "link_all") as sp:
        res = await engine.link_all(ctx.conn, org_id, judge=make_judge(ctx))
        sp["decision"] = {"question": "which records are the same item?", "chosen": res["counts"], "blocked": len(res["blocked"])}
    pos = await ctx.conn.fetch("SELECT id FROM purchase_orders WHERE ($1::uuid IS NULL OR id=$1::uuid) ORDER BY item", inp.po_id)
    trails, claims, sources = [], [], []
    for r in pos:
        t = await engine.trail(ctx.conn, r["id"])
        trails.append({"po": t["po"], "missing": t["missing"], "ordered_qty": t["ordered_qty"], "received_qty": t["received_qty"],
                       "invoiced_qty": t["invoiced_qty"], "needs_review": t["needs_review"],
                       "hops": [{"stage": h["stage"], "title": h["record"]["title"], "confidence": h["confidence"], "status": h["status"],
                                 "method": h["method"], "reasons": h["reasons"]} for h in t["chain"]]})
        po_src = f"purchase_orders:{t['po']['id']}"
        sources.append(Source(kind="row", ref=po_src, quote=t["po"]["item"]))
        for h in t["chain"]:
            if h["stage"] in ("goods_receipt", "invoice"):
                table = "goods_receipts" if h["stage"] == "goods_receipt" else "invoices"
                ref = h["record"]["ref"]
                claims.append({"text": f"{h['record']['title']} is linked to PO '{t['po']['item']}' ({h['confidence']:.2f}, {h['status']}): {'; '.join(h['reasons'][:3])}",
                               "sources": [ref, po_src]})
                sources.append(Source(kind="row", ref=ref))
    for b in res["blocked"]:
        claims.append({"text": b["summary"], "sources": [f"{'goods_receipts' if b['kind'] == 'goods_receipt' else 'invoices'}:{b['id']}"]})
    reviews = res["counts"]["needs_review"]
    return Envelope(
        result={"counts": res["counts"], "trails": trails, "traps_caught": [b["summary"] for b in res["blocked"]],
                "unmatched": [{"kind": u["kind"], "text": u["text"]} for u in res["unmatched"]], "claims": claims,
                "note": "Goods receipts and invoices are synthetic demo data."},
        sources=sources, confidence=0.9 if not reviews else 0.7, needs_human=reviews > 0,
        reason=f"{reviews} link(s) need a person to confirm" if reviews else None,
        meta={"label": "synthetic", "decision": {"chosen": res["counts"], "traps_caught": len(res["blocked"])}})
