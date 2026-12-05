"""Tracker: followup_priority. Which orders do we chase hard, and which can wait?

Each open order gets a score out of 100 from four plain parts, read off the project schedule (a DAG) and the order itself:

  lead time   (30)  an item that takes 10 days to make cannot be rescued late; one that ships in 2 days can (log scale)
  critical    (30)  no slack on the schedule = any delay moves the project end date
  late risk   (25)  the forecast chance it arrives after the need-by date (tracker.lead_time)
  blocks      (15)  how many later activities wait on it in the schedule (descendants in the DAG)

The score sets a tier, and the tier sets how often and how firmly Tracker follows up:
  aggressive  >= 60   every 2 days, firm, a person is told if 2 chases go unanswered
  steady      35-60   every 4 days, polite
  relaxed     < 35    weekly, polite, and only once it looks late
Tracker's wake-up (scheduler) reads the tier from purchase_orders.state, so the cadence is applied without a click.
"""
from __future__ import annotations

import math
import statistics
import uuid
from datetime import date, timedelta

import networkx as nx
from pydantic import BaseModel

from app.harness.core import Envelope, SkillContext, Source, skill
from app.jobs import clock
from app.skills.tracker.critical_items import cpm
from app.skills.tracker.lead_time import item_kind

TIERS = [  # (min score, name, every n days, tone)
    (60, "aggressive", 2, "firm"),
    (35, "steady", 4, "polite"),
    (0, "relaxed", 7, "polite"),
]
WEIGHTS = {"lead_time": 30, "critical": 30, "late_risk": 25, "blocks": 15}


class PriorityIn(BaseModel):
    project_id: str | None = None   # default: the first project


def tier_of(score: float) -> tuple[str, int, str]:
    for lo, name, every, tone in TIERS:
        if score >= lo:
            return name, every, tone
    return TIERS[-1][1:]  # pragma: no cover


def score_order(lead_days: float, slack_days: float | None, p_late: float, downstream: int) -> dict:
    """The four parts (rounded) and the total. slack None = the order is not on the schedule."""
    parts = {
        # log scale: 2 days -> 7, 10 days -> 16, 30 days -> 23, 90+ days -> 30 points
        "lead_time": WEIGHTS["lead_time"] * min(math.log1p(max(lead_days, 0)) / math.log1p(90), 1.0),
        "critical": 0.0 if slack_days is None else WEIGHTS["critical"] * max(0.0, 1 - max(slack_days, 0) / 14),
        "late_risk": WEIGHTS["late_risk"] * min(max(p_late, 0.0), 1.0),
        "blocks": WEIGHTS["blocks"] * min(downstream / 4, 1.0),
    }
    parts = {k: round(v, 1) for k, v in parts.items()}
    return {"parts": parts, "score": round(sum(parts.values()), 1)}


def why(o: dict) -> str:
    bits = [f"{o['lead_days']:.0f}-day lead time"]
    if o["on_critical_path"]:
        bits.append("on the critical path")
    elif o["slack_days"] is not None:
        bits.append(f"{o['slack_days']:.0f} days of slack")
    if o["p_late"] >= 0.5:
        bits.append(f"{round(o['p_late'] * 100)}% likely late")
    if o["downstream"]:
        bits.append(f"{o['downstream']} later step{'s wait' if o['downstream'] > 1 else ' waits'} on it")
    return ", ".join(bits)


def rank(orders: list[dict], acts: list[dict], today: date) -> dict:
    """orders: id, item, vendor, lead_days, need_by, promised_date, p_late, last_chased (date|None), unanswered.
    acts: schedule activities (code, name, duration_days, depends_on, po_id). Pure function, easy to test."""
    g = nx.DiGraph()
    for a in acts:
        g.add_node(a["code"])
        for d in a["depends_on"]:
            g.add_edge(d, a["code"])
    plan = cpm(acts) if acts else None
    by_po = {str(a["po_id"]): a for a in acts if a.get("po_id")}
    out = []
    for o in orders:
        a = by_po.get(str(o["id"]))
        slack = plan["slack"][a["code"]] if a and plan else None
        downstream = len(nx.descendants(g, a["code"])) if a else 0
        s = score_order(o["lead_days"], slack, o["p_late"], downstream)
        tier, every, tone = tier_of(s["score"])
        looks_late = o["promised_date"] > o["need_by"] or o["p_late"] > 0.5
        # a long-lead item is chased from the day its lead time starts to matter, not only once it looks late
        window_opens = o["need_by"] - timedelta(days=round(o["lead_days"]) + 3)
        active = looks_late or (tier != "relaxed" and today >= window_opens)
        if tier == "aggressive" and o.get("unanswered", 0) >= 2:
            tone = "firm, and a person is told"
        nxt = None
        if active:
            nxt = today if o.get("last_chased") is None else max(today, o["last_chased"] + timedelta(days=every))
        row = {"po_id": str(o["id"]), "item": o["item"], "vendor": o.get("vendor"), "activity": a["code"] if a else None,
               "lead_days": round(o["lead_days"], 1), "slack_days": slack, "on_critical_path": slack == 0,
               "p_late": round(o["p_late"], 2), "downstream": downstream, **s, "tier": tier, "every_days": every, "tone": tone,
               "active": active, "next_chase": nxt.isoformat() if nxt else None,
               "last_chased": o["last_chased"].isoformat() if o.get("last_chased") else None,
               "unanswered": o.get("unanswered", 0), "need_by": o["need_by"].isoformat(), "promised": o["promised_date"].isoformat()}
        row["why"] = why(row)
        out.append(row)
    out.sort(key=lambda r: -r["score"])
    graph = None
    if plan:
        po_of = {a["code"]: str(a["po_id"]) for a in acts if a.get("po_id")}
        graph = {"project_days": plan["end"], "critical_path": plan["critical_path"],
                 "nodes": [{"code": a["code"], "name": a["name"], "start": plan["es"][a["code"]], "finish": plan["ef"][a["code"]],
                            "slack": plan["slack"][a["code"]], "critical": plan["slack"][a["code"]] == 0, "po_id": po_of.get(a["code"])}
                           for a in sorted(acts, key=lambda a: (plan["es"][a["code"]], a["code"]))],
                 "edges": [{"from": u, "to": v, "critical": plan["slack"][u] == 0 and plan["slack"][v] == 0
                            and plan["ef"][u] == plan["es"][v]} for u, v in g.edges]}
    return {"orders": out, "graph": graph, "tiers": [{"name": n, "min_score": lo, "every_days": e, "tone": t} for lo, n, e, t in TIERS],
            "weights": WEIGHTS}


@skill(id="tracker.followup_priority", input=PriorityIn, label="demo", handoff_below=0.0,
       description="Rank open orders for follow-up using the project schedule (a DAG): long lead time, no slack, high "
                   "late risk and many steps waiting on it mean chase every 2 days and firmly; short lead and plenty of "
                   "slack mean a weekly polite check. Tracker applies the cadence on its own.")
async def followup_priority(ctx: SkillContext, inp: PriorityIn) -> Envelope:
    c = ctx.conn
    pid = uuid.UUID(inp.project_id) if inp.project_id else await c.fetchval("SELECT id FROM projects ORDER BY name LIMIT 1")
    acts = [dict(r) for r in await c.fetch(
        "SELECT code, name, duration_days, depends_on, po_id FROM schedule_activities WHERE project_id=$1 ORDER BY code", pid)]
    hist = [dict(r) for r in await c.fetch("SELECT vendor_id, item_kind, actual_days FROM delivery_history")]
    pos = await c.fetch(
        """SELECT po.id, po.item, po.vendor_id, v.name vendor, po.need_by, po.promised_date, po.state,
                  (SELECT max(at)::date FROM vendor_messages m WHERE m.po_id=po.id AND m.direction='out') last_out,
                  (SELECT max(at)::date FROM vendor_messages m WHERE m.po_id=po.id AND m.direction='in') last_in,
                  (SELECT count(*) FROM vendor_messages m WHERE m.po_id=po.id AND m.direction='out'
                     AND m.at > coalesce((SELECT max(at) FROM vendor_messages i WHERE i.po_id=po.id AND i.direction='in'), 'epoch')) unanswered
           FROM purchase_orders po JOIN vendors v ON v.id=po.vendor_id WHERE po.status='open'""")
    today = clock.today()
    orders = []
    for p in pos:
        kind = item_kind(p["item"])
        days = [h["actual_days"] for h in hist if h["vendor_id"] == p["vendor_id"] and h["item_kind"] == kind] \
            or [h["actual_days"] for h in hist if h["item_kind"] == kind]
        lead = float(statistics.median(days)) if days else float(max((p["promised_date"] - today).days, 1))
        orders.append({"id": p["id"], "item": p["item"], "vendor": p["vendor"], "lead_days": lead, "need_by": p["need_by"],
                       "promised_date": p["promised_date"], "p_late": float((p["state"] or {}).get("p_late", 0) or 0),
                       "last_chased": p["last_out"], "unanswered": int(p["unanswered"] or 0)})
    async with ctx.tracer.span("tracker", "followup_priority") as sp:
        r = rank(orders, acts, today)
        sp["decision"] = {"question": "Which orders do we chase hardest?",
                          "order": [f"{o['item'].split(',')[0]}: {o['tier']} ({o['score']:.0f})" for o in r["orders"]]}
    for o in r["orders"]:   # Tracker's wake-up reads this to decide when and how firmly to chase
        await c.execute("UPDATE purchase_orders SET state = state || $2::jsonb WHERE id=$1", uuid.UUID(o["po_id"]),
                        {"priority": o["score"], "tier": o["tier"], "chase_every_days": o["every_days"], "chase_tone": o["tone"],
                         "chase_active": o["active"]})
    top = r["orders"][0] if r["orders"] else None
    return Envelope(
        result=r, sources=[Source(kind="row", ref=f"schedule_activities:project={pid}"), Source(kind="row", ref="delivery_history")],
        confidence=0.85, needs_human=False,
        reason=(f"Chase {top['item']} hardest: {top['why']}." if top else "No open orders."),
        meta={"label": "demo", "decision": {"tiers": {o["item"]: o["tier"] for o in r["orders"]}}})
