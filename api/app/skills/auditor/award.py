"""Award card: one recommendation that combines every check the Auditor ran on a package.

Reads the latest result of bid leveling, Cartel Lens, spec compliance, track record and One Question for the package.
A vendor is out if it is in a flagged pair, fails a spec clause outright, or has a public red flag.
Among the rest, the lowest leveled total (middle of its range) wins. If the open question could change that, we hold.

With propose=true it also asks a person to approve the award. Approving creates the purchase order Tracker then watches
(see app/jobs/approvals.py, action "award").
"""
from __future__ import annotations

import re
from datetime import date, timedelta

from pydantic import BaseModel, Field

from app.harness.core import Envelope, SkillContext, Source, skill
from app.jobs import clock

WEEKS_RE = re.compile(r"(\d+)\s*weeks?", re.I)
DAYS_RE = re.compile(r"(\d+)\s*days?", re.I)
CHECKS = ["auditor.bid_leveling", "auditor.cartel_lens", "auditor.compliance", "auditor.track_record", "auditor.one_question"]


class AwardIn(BaseModel):
    package_id: str
    propose: bool = Field(False, description="True = ask a person to approve the award (creates an approval)")
    vendor: str | None = Field(None, description="Bid letter to award anyway (overrides the pick; needs a reason)")
    reason: str | None = None


async def _latest(conn, skill_id: str, package_id: str):
    return await conn.fetchrow("""SELECT output, job_id, finished_at FROM job_steps WHERE skill_id=$1 AND status='done'
                                  AND input->>'package_id'=$2 ORDER BY finished_at DESC LIMIT 1""", skill_id, package_id)


def _delivery(comp: dict, v: str) -> dict:
    """The spec's delivery clause for this bid: status, the words, and weeks/days if a number is there."""
    for c in comp.get("clauses") or []:
        if "deliver" in c.get("text", "").lower():
            cell = ((comp.get("matrix") or {}).get(c["id"]) or {}).get(v) or {}
            words = " ".join(str(cell.get(k) or "") for k in ("quote", "evidence", "value"))
            days = None
            if m := WEEKS_RE.search(words):
                days = int(m.group(1)) * 7
            elif m := DAYS_RE.search(words):
                days = int(m.group(1))
            return {"clause": c["id"], "clause_text": c["text"], "status": cell.get("status", "not checked"),
                    "words": (cell.get("quote") or cell.get("evidence") or "")[:200], "days": days}
    return {"clause": None, "status": "no delivery clause in the spec", "words": "", "days": None}


def decide(lev: dict, cart: dict, comp: dict, track: dict | None, oq: dict | None, need_by: date | None, today: date,
           override: str | None = None) -> dict:
    """Pure function: everything the card shows. Easy to test."""
    names = lev.get("vendors") or {}
    totals = lev.get("totals") or {}
    flagged_pairs = cart.get("flagged") or []
    summary = comp.get("summary") or {}
    issues = comp.get("issues") or []
    rec_by = {r.get("short"): r for r in (track or {}).get("vendors") or []}
    rows = []
    for v in sorted(totals):
        t = totals[v]
        lo, hi = t["adjusted_range"]
        pairs = [p for p in flagged_pairs if v in p]
        fails = [i for i in issues if i["vendor"] == v and i["status"] == "does_not_comply"]
        excluded = [i for i in issues if i["vendor"] == v and i["status"] == "excluded"]
        rec = rec_by.get(v)
        dl = _delivery(comp, v)
        promised = today + timedelta(days=dl["days"]) if dl["days"] else None
        why_out = []
        if pairs:
            why_out.append(f"collusion flag with {', '.join(p.replace(v, '') for p in pairs)}")
        if fails:
            why_out.append(f"fails spec {', '.join(i['clause'] for i in fails)}")
        if rec and rec.get("red_flag"):
            why_out.append("public red flag")
        rows.append({
            "short": v, "vendor": names.get(v, v), "quoted": t["quoted"], "range": [lo, hi], "mid": (lo + hi) / 2,
            "excluded_items": t.get("excluded_items", 0),
            "spec": {"fails": [{"clause": i["clause"], "evidence": i.get("evidence"), "quote": i.get("quote")} for i in fails],
                     "excluded": [i["clause"] for i in excluded], "summary": summary.get(v)},
            "collusion": {"flagged": bool(pairs), "pairs": pairs},
            "record": ({"checked": True, "red_flag": bool(rec.get("red_flag")), "text": rec.get("public_search")} if rec
                       else {"checked": False, "red_flag": False, "text": "Not checked yet"}),
            "delivery": {**dl, "promised": promised.isoformat() if promised else None,
                         "need_by": need_by.isoformat() if need_by else None,
                         "late_days": (promised - need_by).days if promised and need_by else None},
            "eligible": not why_out, "why_out": why_out,
        })
    eligible = sorted([r for r in rows if r["eligible"]], key=lambda r: r["mid"])
    pick = eligible[0] if eligible else None

    # the open question, and the answer that would change the pick
    question = None
    q = (oq or {}).get("question")
    answered = bool(((oq or {}).get("reply") or {}).get("accepted_as_fact")) or (q or {}).get("about") in ((oq or {}).get("known") or {})
    if q and not answered and ":" in str(q.get("about", "")):
        qv, code = q["about"].split(":", 1)
        rng = next((r["range_inr"] for r in (oq.get("questions_ranked") or []) if r["unknown"] == q["about"]), None)
        qrow = next((r for r in rows if r["short"] == qv), None)
        flip = None
        holds = False
        if qrow and rng:
            base = qrow["mid"] - (rng[0] + rng[1]) / 2          # its total without the unknown item
            others = [r for r in eligible if r["short"] != qv]
            if not qrow["eligible"]:
                flip = f"No answer changes the pick: bid {qv} is out ({'; '.join(qrow['why_out'])})."
            elif others:
                x = others[0]["mid"] - base
                if pick and pick["short"] == qv:
                    flip = f"If {qrow['vendor']} prices {code} above ₹{x:,.0f}, bid {others[0]['short']} becomes cheaper."
                else:
                    flip = f"If {qrow['vendor']} prices {code} below ₹{x:,.0f}, bid {qv} becomes the cheapest."
                holds = rng[0] < x < rng[1]
            else:
                flip = f"Bid {qv} is the only bid left, so the answer changes the price, not the pick."
        question = {"to": q.get("to"), "about": q["about"], "text": q.get("text"), "range": rng, "flip": flip, "changes_pick": holds}

    if override:
        chosen = next((r for r in rows if r["short"] == override), None)
        status = "override" if chosen else "do_not_award"
        headline = f"Award bid {override} anyway (a person's decision)" if chosen else f"No bid {override} in this package"
    elif not pick:
        chosen, status = None, "do_not_award"
        headline = "Do not award yet: no bid passes every check"
    elif question and question["changes_pick"]:
        chosen, status = pick, "hold"
        headline = f"Do not award yet: ask {question['to']} first, the answer can change the pick"
    else:
        chosen, status = pick, "recommend"
        headline = f"Award to bid {pick['short']}, {pick['vendor']}"
    return {"status": status, "headline": headline, "pick": chosen["short"] if chosen else None, "rows": rows, "question": question,
            "missing_checks": []}


@skill(id="auditor.award", input=AwardIn, label="demo", handoff_below=0.0,
       description="One award recommendation for a package from leveling, Cartel Lens, spec compliance, track record and "
                   "One Question. With propose=true it asks a person to approve; approving creates the purchase order.")
async def award(ctx: SkillContext, inp: AwardIn) -> Envelope:
    c = ctx.conn
    got = {s: await _latest(c, s, inp.package_id) for s in CHECKS}
    out = {s: (r["output"] or {}).get("result", {}) if r else None for s, r in got.items()}
    pkg = await c.fetchrow("SELECT id, name, need_by FROM packages WHERE id=$1::uuid", inp.package_id)
    if pkg is None or not out["auditor.bid_leveling"]:
        return Envelope(result={"status": "no_data", "headline": "Run checks first: there is no leveled result for this package yet",
                                "rows": [], "evidence": {}}, confidence=0.0, needs_human=False, meta={"label": "demo"})
    today = clock.now().date()
    res = decide(out["auditor.bid_leveling"], out["auditor.cartel_lens"] or {}, out["auditor.compliance"] or {},
                 out["auditor.track_record"], out["auditor.one_question"], pkg["need_by"], today, inp.vendor)
    res["missing_checks"] = [s.split(".")[1] for s, r in got.items() if r is None]
    res["evidence"] = {s.split(".")[1]: {"job_id": str(r["job_id"]), "finished_at": r["finished_at"].isoformat() if r["finished_at"] else None}
                       for s, r in got.items() if r}
    res["package"] = {"id": str(pkg["id"]), "name": pkg["name"], "need_by": pkg["need_by"].isoformat() if pkg["need_by"] else None}

    proposal = None
    if inp.propose and res["pick"] and res["status"] in ("recommend", "override", "hold"):
        if inp.vendor and not (inp.reason or "").strip():
            return Envelope(result={**res, "error": "A reason is needed to award against the recommendation."}, confidence=0.0,
                            needs_human=False, meta={"label": "demo"})
        row = next(r for r in res["rows"] if r["short"] == res["pick"])
        vid = await c.fetchval("""SELECT v.id FROM vendors v JOIN bids b ON b.vendor_id=v.id
                                  WHERE b.package_id=$1::uuid AND v.short=$2""", inp.package_id, row["short"])
        promised = row["delivery"]["promised"] or (pkg["need_by"].isoformat() if pkg["need_by"] else today.isoformat())
        proposal = {"action": "award", "payload": {
            "package_id": inp.package_id, "package": pkg["name"], "vendor_id": str(vid), "short": row["short"], "to": row["vendor"],
            "amount_inr": round(row["mid"]), "quoted_inr": row["quoted"], "range_inr": row["range"],
            "need_by": res["package"]["need_by"] or today.isoformat(), "promised_date": promised,
            "override": bool(inp.vendor), "reason": inp.reason, "status_when_proposed": res["status"],
            "text": f"Award {pkg['name']} to {row['vendor']} (bid {row['short']}) at about ₹{row['mid']:,.0f}"}}
    conf = {"recommend": 0.8, "hold": 0.5, "override": 0.4, "do_not_award": 0.6}.get(res["status"], 0.5)
    return Envelope(
        result=res,
        sources=[Source(kind="row", ref=f"job:{e['job_id']}", quote=f"latest {k} result") for k, e in res["evidence"].items()],
        confidence=conf,
        needs_human=proposal is not None,
        reason=("Awarding a package needs a person's approval." if proposal else None),
        meta={"label": "demo", "proposal": proposal,
              "decision": {"status": res["status"], "pick": res["pick"], "headline": res["headline"]}})
