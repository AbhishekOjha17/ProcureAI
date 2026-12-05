"""Auditor agent: bid_leveling, cartel_lens, one_question (real) + track_record, compliance (stubs)."""
from __future__ import annotations

import itertools
import re
import uuid

import numpy as np
from pydantic import BaseModel, Field

from app.harness.core import Envelope, SkillContext, Source, skill
from app.models.runtime import models
from app.skills.auditor import bidparse


class PackageIn(BaseModel):
    package_id: str = Field(description="Package id (uuid)")


async def load_package(ctx: SkillContext, package_id: str) -> dict:
    pid = uuid.UUID(package_id)
    pkg = await ctx.conn.fetchrow("SELECT * FROM packages WHERE id=$1", pid)
    if pkg is None:
        raise ValueError(f"package {package_id} not found")
    rows = await ctx.conn.fetch(
        """SELECT b.id bid_id, b.total, v.id vendor_id, v.short, v.name vendor, d.id doc_id, d.filename, d.content
           FROM bids b JOIN vendors v ON v.id=b.vendor_id LEFT JOIN documents d ON d.id=b.document_id
           WHERE b.package_id=$1 ORDER BY v.short""", pid)
    bids = [dict(r) for r in rows]
    for b in bids:
        b["stored_lines"] = [dict(x) for x in await ctx.conn.fetch(
            "SELECT item_code, description, kind, qty, unit, unit_price, page, status FROM bid_lines WHERE bid_id=$1 ORDER BY line_no", b["bid_id"])]
    return {"package": dict(pkg), "bids": bids}


def parse_bid(b: dict) -> bidparse.ParsedBid:
    """Parse the bid PDF. If it is not in our row format (an uploaded bid), use the lines stored at upload time."""
    pb = bidparse.parse(bytes(b["content"]))
    stored = b.get("stored_lines") or []
    if len(pb.lines) < 3 and len(stored) >= 3:
        pb.lines = [bidparse.BidLine(code=x["item_code"], description=x["description"], kind=x["kind"], qty=float(x["qty"]),
                                     unit=x["unit"], unit_price=float(x["unit_price"]) if x["unit_price"] is not None else None,
                                     page=x["page"] or 1) for x in stored if x["status"] != "unmatched"]
    return pb


MIN_SHARED_LINES = 5   # below this, a pair comparison is noise (e.g. a partial bid with 2 labour lines)


def doc_ref(doc_id, page=None) -> str:
    return f"document:{doc_id}" + (f"#page={page}" if page else "")


# ------------------------------------------------------------------ bid leveling
@skill(id="auditor.bid_leveling", input=PackageIn, label="demo", handoff_below=0.5,
       description="Level all bids of a package line by line. Marks excluded items and turns them into price ranges "
                   "using the other bidders' prices, so totals are compared like for like.")
async def bid_leveling(ctx: SkillContext, inp: PackageIn) -> Envelope:
    return await level(ctx, inp.package_id)


async def level(ctx: SkillContext, package_id: str) -> Envelope:
    """Shared helper (plain function, not a skill call) used by bid_leveling and one_question."""
    data = await load_package(ctx, package_id)
    parsed, sources = {}, []
    async with ctx.tracer.span("auditor", "parse_bid_pdfs") as sp:
        for b in data["bids"]:
            parsed[b["short"]] = parse_bid(b)
            sources.append(Source(kind="doc", ref=doc_ref(b["doc_id"]), quote=b["filename"]))
        sp["attrs"]["bids"] = len(parsed)
    codes = sorted({l.code for p in parsed.values() for l in p.lines})
    desc = {l.code: l.description for p in parsed.values() for l in p.lines}
    qty = {l.code: l.qty for p in parsed.values() for l in p.lines}
    price = {v: {l.code: l.unit_price for l in p.lines} for v, p in parsed.items()}
    page = {v: {l.code: l.page for l in p.lines} for v, p in parsed.items()}
    matrix, exclusions = [], []
    for c in codes:
        row = {"code": c, "description": desc[c], "qty": qty[c], "prices": {}}
        for v in parsed:
            p = price[v].get(c)
            if p is None:
                others = [price[o][c] for o in parsed if o != v and price[o].get(c)]
                lo, hi = (min(others) * qty[c], max(others) * qty[c]) if others else (0.0, 0.0)
                row["prices"][v] = {"status": "excluded" if c in price[v] else "not_mentioned", "range": [lo, hi]}
                exclusions.append({"vendor": v, "code": c, "description": desc[c], "range_inr": [round(lo), round(hi)],
                                   "sources": [doc_ref(data['bids'][list(parsed).index(v)]['doc_id'], page[v].get(c))]})
            else:
                row["prices"][v] = {"status": "included", "unit_price": p, "amount": p * qty[c]}
        matrix.append(row)
    totals = {}
    for v, p in parsed.items():
        quoted = sum(l.unit_price * l.qty for l in p.lines if l.unit_price)
        add = [e["range_inr"] for e in exclusions if e["vendor"] == v]
        totals[v] = {"quoted": round(quoted), "adjusted_range": [round(quoted + sum(a[0] for a in add)),
                                                                   round(quoted + sum(a[1] for a in add))],
                     "excluded_items": len(add), "lead_weeks": None}
    unread = sum(len(p.unparsed_rows) for p in parsed.values())
    conf = 0.9 if unread == 0 else 0.55
    claims = [{"text": f"{e['vendor']} excludes {e['code']} ({e['description']})", "sources": e["sources"]} for e in exclusions]
    return Envelope(result={"vendors": {v: data["bids"][i]["vendor"] for i, v in enumerate(parsed)}, "matrix": matrix,
                            "totals": totals, "exclusions": exclusions, "claims": claims, "unparsed_rows": unread},
                    sources=sources, confidence=conf,
                    reason=None if unread == 0 else f"{unread} rows could not be read; please check them",
                    meta={"label": "demo", "decision": {"chosen": "levelled", "exclusions": len(exclusions)}})


# ------------------------------------------------------------------ cartel lens
@skill(id="auditor.cartel_lens", input=PackageIn, label="synthetic", handoff_below=0.0,
       description="Check every pair of bids for signs they were not priced independently: price ratios on labour lines, "
                   "shared wording and misspellings, PDF metadata and contact details. Flags a pair only when 2+ signal "
                   "types agree, and always routes a flag to a person (compliance), never to the vendor.")
async def cartel_lens(ctx: SkillContext, inp: PackageIn) -> Envelope:
    m = models()
    data = await load_package(ctx, inp.package_id)
    rfq = data["package"]["rfq_text"]
    parsed = {b["short"]: parse_bid(b) for b in data["bids"]}
    docs = {b["short"]: b["doc_id"] for b in data["bids"]}
    pairs, flagged = [], []
    for x, y in itertools.combinations(sorted(parsed), 2):
        async with ctx.tracer.span("model", f"pair_model.{x}{y}") as sp:
            others = [parsed[v] for v in parsed if v not in (x, y)]
            feats, ev = bidparse.pair_features(parsed[x], parsed[y], rfq, others)
            score = m.pair.score(feats) if m.pair else {"probability": None, "shap": {}}
            agree = ev["signal_types_agreeing"]
            enough = ev["price"]["lines_compared"] >= MIN_SHARED_LINES
            is_flag = bool(enough and score["probability"] is not None and score["probability"] >= 0.5 and len(agree) >= 2)
            if not enough:
                ev["note"] = f"Only {ev['price']['lines_compared']} priced labour lines in common (need {MIN_SHARED_LINES}): not enough to judge, never flagged."
            sp["decision"] = {"question": f"Were {x} and {y} priced independently?",
                              "probability_not_independent": score["probability"], "signal_types": agree,
                              "rule": f"flag only if probability >= 0.5 AND 2+ signal types agree AND >= {MIN_SHARED_LINES} shared priced lines",
                              "flagged": is_flag}
        item = {"pair": x + y, "probability": score["probability"], "features": feats, "shap": score["shap"],
                "evidence": ev, "flagged": is_flag,
                "sources": [doc_ref(docs[x], 1), doc_ref(docs[y], 1)]}
        pairs.append(item)
        if is_flag:
            flagged.append(item)
    screens = bidparse.tender_screens([p.total for p in parsed.values()])
    claims = [{"text": f"Bids {f['pair'][0]} and {f['pair'][1]}: independence not established "
                       f"({', '.join(f['evidence']['signal_types_agreeing'])})", "sources": f["sources"]} for f in flagged]
    result = {"pairs": pairs, "flagged": [f["pair"] for f in flagged], "tender_screens": screens,
              "tender_screens_note": "Descriptive only. A model on 155,335 real EU lots could not separate cartel lots "
                                     "from price screens alone (ROC-AUC 0.62), so no probability is shown here.",
              "wording": "independence not established", "route_to": "compliance", "claims": claims,
              "model_card": {"label": "synthetic", "roc_auc": m.pair.metrics.get("roc_auc") if m.pair else None,
                             "data": m.pair.metrics.get("data") if m.pair else None}}
    srcs = [Source(kind="doc", ref=doc_ref(docs[v]), quote=f"bid {v}") for v in docs]
    srcs.append(Source(kind="model", ref="models/cartel_lens/pair_model.txt", quote="LightGBM pair model, synthetic training"))
    if m.pair is None:
        return Envelope(result=result, sources=srcs, confidence=0.0, needs_human=True,
                        reason="pair model not loaded; showing raw evidence only", meta={"label": "synthetic"})
    return Envelope(result=result, sources=srcs, confidence=0.85, needs_human=bool(flagged),
                    reason=(f"Pair {', '.join(result['flagged'])}: independence not established. Route to compliance; "
                            "do not contact the vendors about this.") if flagged else None,
                    meta={"label": "synthetic", "decision": {"flagged": result["flagged"], "pairs_checked": len(pairs)}})


# ------------------------------------------------------------------ one question
class OneQuestionIn(BaseModel):
    package_id: str
    known: dict[str, float] = Field(default_factory=dict, description="Facts already confirmed, e.g. {'B:LB-13': 0}")
    reply_text: str | None = Field(None, description="Vendor's reply to the last question, if any")
    draws: int = 10_000


def _p_win(totals: dict, unknowns: list[dict], known: dict, draws: int, rng: np.random.Generator) -> dict:
    vs = list(totals)
    sims = np.array([[totals[v]["quoted"]] * draws for v in vs], dtype=float)
    for u in unknowns:
        k = f"{u['vendor']}:{u['code']}"
        i = vs.index(u["vendor"])
        sims[i] += known[k] if k in known else rng.uniform(u["range_inr"][0], u["range_inr"][1], draws)
    win = np.bincount(sims.argmin(0), minlength=len(vs)) / draws
    return {v: float(w) for v, w in zip(vs, win)}


AMOUNT_RE = re.compile(r"(?:INR|Rs\.?|₹)?\s?([\d,]{4,})(?:\.\d+)?")


@skill(id="auditor.one_question", input=OneQuestionIn, label="demo", handoff_below=0.0,
       description="Find the single question to a vendor that most reduces the chance of awarding to the wrong bidder "
                   "(Monte Carlo over excluded items), draft it, and read the vendor's reply for hedging.")
async def one_question(ctx: SkillContext, inp: OneQuestionIn) -> Envelope:
    lev = await level(ctx, inp.package_id)
    totals, unknowns = lev.result["totals"], lev.result["exclusions"]
    known = dict(inp.known)
    reply = None
    if inp.reply_text:
        h = models().hedge.score(inp.reply_text) if models().hedge else {"hedge": None}
        amt = [float(a.replace(",", "")) for a in AMOUNT_RE.findall(inp.reply_text)]
        open_u = [u for u in unknowns if f"{u['vendor']}:{u['code']}" not in known]
        # The hedge model was trained on delivery-date replies. For a price answer we also accept an explicit
        # rule: a number + commitment words + no hedge words counts as firm.
        firm = (h["hedge"] is not None and h["hedge"] < 0.3) or bool(amt and h.get("commitment_words") and not h.get("hedge_words"))
        if firm and amt and open_u:
            known[f"{open_u[0]['vendor']}:{open_u[0]['code']}"] = amt[0]
        reply = {**h, "amounts_found": amt, "accepted_as_fact": bool(firm and amt),
                 "next": "accepted" if firm and amt else "ask to confirm in writing with a number"}
    rng = np.random.default_rng(7)
    base = _p_win(totals, unknowns, known, inp.draws, rng)
    leader = max(base, key=base.get)
    p_wrong = 1 - base[leader]
    ranked = []
    for u in unknowns:
        k = f"{u['vendor']}:{u['code']}"
        if k in known:
            continue
        # value of knowing u: average P(wrong award) after learning it, over 9 possible answers in its range
        after = []
        for val in np.linspace(u["range_inr"][0], u["range_inr"][1], 9):
            pw = _p_win(totals, unknowns, {**known, k: val}, 2000, rng)
            after.append(1 - max(pw.values()))
        ranked.append({"unknown": k, "description": u["description"], "range_inr": u["range_inr"],
                       "p_wrong_now": round(p_wrong, 4), "p_wrong_if_known": round(float(np.mean(after)), 4),
                       "value": round(p_wrong - float(np.mean(after)), 4), "sources": u["sources"]})
    ranked.sort(key=lambda r: -r["value"])
    question = None
    if ranked:
        top = ranked[0]
        vname = lev.result["vendors"][top["unknown"].split(":")[0]]
        fallback = (f"Dear {vname} team, your offer for the LT switchgear package lists {top['description']} "
                    f"({top['unknown'].split(':')[1]}) as excluded. Could you confirm in writing whether it is included, "
                    f"and if not, your price for it? We need a number to compare offers fairly.")
        res = await ctx.llm("draft_question", [
            {"role": "system", "content": "You write short, polite procurement emails. One question only. No pleasantries beyond one line. Under 90 words."},
            {"role": "user", "content": f"Vendor: {vname}. Item they excluded: {top['description']} ({top['unknown'].split(':')[1]}). "
                                        f"Ask whether it is included, and if not, their price. Ask for a written number."}],
            fallback=fallback, max_tokens=300)
        question = {"to": vname, "about": top["unknown"], "text": res["text"], "drafted_by": res["provider"],
                    "fallback_used": res.get("fallback_used", False)}
    claims = [{"text": f"{r['unknown']} unknown, range INR {r['range_inr'][0]:,}–{r['range_inr'][1]:,}", "sources": r["sources"]}
              for r in ranked[:3]]
    return Envelope(
        result={"p_win": {v: round(p, 4) for v, p in base.items()}, "leader": leader, "p_wrong_award": round(p_wrong, 4),
                "questions_ranked": ranked, "question": question, "reply": reply, "known": known, "claims": claims},
        sources=[Source(kind="row", ref=f"package:{inp.package_id}", quote="levelled bids")],
        confidence=round(1 - p_wrong, 3),
        needs_human=question is not None,
        reason=("Sending a question to a vendor needs approval." if question else None),
        meta={"label": "demo", "proposal": {"action": "send_question", "payload": question} if question else None,
              "decision": {"leader": leader, "p_win_leader": round(base[leader], 4),
                           "best_question": ranked[0]["unknown"] if ranked else None}})


# ------------------------------------------------------------------ stubs (labelled)
def _stub(sid: str, desc: str):
    @skill(id=sid, input=PackageIn, status="stub", label="demo", handoff_below=0.0, description=desc + " (Round 1: stub)")
    async def _f(ctx: SkillContext, inp: PackageIn) -> Envelope:
        return Envelope(result={"demo": True, "message": f"{sid} is a Round 2 skill; this is a labelled placeholder."},
                        confidence=0.0, needs_human=True, reason="stub skill", meta={"label": "demo"})
    return _f


