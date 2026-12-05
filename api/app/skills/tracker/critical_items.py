"""Tracker: critical_items. Which orders can't slip without delaying the whole project?

Classic critical path method on the project's activity network (schedule_activities):
forward pass (earliest start/finish), backward pass (latest start/finish), slack = latest - earliest.
Then each open order is checked: if the vendor's promise (plus what we believe about slippage) eats more
than the activity's slack, the project end date moves.
"""
from __future__ import annotations

import uuid

import networkx as nx
from pydantic import BaseModel

from app.harness.core import Envelope, SkillContext, Source, skill
from app.jobs import clock


class ProjectIn(BaseModel):
    project_id: str | None = None   # default: the first project


def cpm(acts: list[dict]) -> dict:
    g = nx.DiGraph()
    for a in acts:
        g.add_node(a["code"], dur=a["duration_days"])
        for d in a["depends_on"]:
            g.add_edge(d, a["code"])
    if not nx.is_directed_acyclic_graph(g):
        raise ValueError("schedule has a loop")
    es, ef = {}, {}
    for n in nx.topological_sort(g):
        es[n] = max((ef[p] for p in g.predecessors(n)), default=0)
        ef[n] = es[n] + g.nodes[n]["dur"]
    end = max(ef.values())
    ls, lf = {}, {}
    for n in reversed(list(nx.topological_sort(g))):
        lf[n] = min((ls[s] for s in g.successors(n)), default=end)
        ls[n] = lf[n] - g.nodes[n]["dur"]
    return {"end": end, "es": es, "ef": ef, "ls": ls, "lf": lf, "slack": {n: ls[n] - es[n] for n in g},
            "critical_path": [n for n in nx.topological_sort(g) if ls[n] - es[n] == 0]}


@skill(id="tracker.critical_items", input=ProjectIn, label="demo", handoff_below=0.0,
       description="Critical path over the project schedule: which activities have zero slack, and which open orders "
                   "would move the project end date if they arrive as the vendor now promises.")
async def critical_items(ctx: SkillContext, inp: ProjectIn) -> Envelope:
    pid = uuid.UUID(inp.project_id) if inp.project_id else await ctx.conn.fetchval("SELECT id FROM projects ORDER BY name LIMIT 1")
    rows = [dict(r) for r in await ctx.conn.fetch(
        """SELECT a.code, a.name, a.duration_days, a.depends_on, a.po_id, po.item, po.need_by, po.promised_date, po.state, v.name vendor
           FROM schedule_activities a LEFT JOIN purchase_orders po ON po.id=a.po_id LEFT JOIN vendors v ON v.id=po.vendor_id
           WHERE a.project_id=$1 ORDER BY a.code""", pid)]
    if not rows:
        return Envelope(result={"activities": []}, confidence=0.0, needs_human=True, reason="No schedule loaded for this project",
                        meta={"label": "demo"})
    async with ctx.tracer.span("tracker", "critical_path") as sp:
        r = cpm(rows)
        today = clock.today()
        orders = []
        for a in rows:
            if not a["po_id"]:
                continue
            slip = float((a["state"] or {}).get("belief_slip", 0))
            late_days = max(0, (a["promised_date"] - a["need_by"]).days + slip)
            moves_end_by = max(0, late_days - r["slack"][a["code"]])
            orders.append({"activity": a["code"], "item": a["item"], "vendor": a["vendor"], "slack_days": r["slack"][a["code"]],
                           "expected_late_days": late_days, "moves_project_end_by_days": moves_end_by,
                           "on_critical_path": r["slack"][a["code"]] == 0, "po_id": str(a["po_id"]),
                           "days_to_need": (a["need_by"] - today).days})
        orders.sort(key=lambda o: (-o["moves_project_end_by_days"], o["slack_days"]))
        sp["decision"] = {"critical_path": r["critical_path"], "project_days": r["end"],
                          "most_critical": orders[0]["item"] if orders else None}
    acts = [{"code": a["code"], "name": a["name"], "duration_days": a["duration_days"], "depends_on": a["depends_on"],
             "early_start": r["es"][a["code"]], "early_finish": r["ef"][a["code"]], "slack_days": r["slack"][a["code"]],
             "critical": r["slack"][a["code"]] == 0, "item": a["item"]} for a in rows]
    risky = [o for o in orders if o["moves_project_end_by_days"] > 0]
    return Envelope(
        result={"project_days": r["end"], "critical_path": r["critical_path"], "activities": acts, "orders": orders,
                "claims": [{"text": f"{o['item']} would move the project end by {o['moves_project_end_by_days']:.0f} days",
                            "sources": [f"purchase_orders:{o['po_id']}", "schedule_activities"]} for o in risky]},
        sources=[Source(kind="row", ref=f"schedule_activities:project={pid}")],
        confidence=0.9, needs_human=bool(risky),
        reason=(f"{len(risky)} order(s) would delay the project end date." if risky else None),
        meta={"label": "demo", "decision": {"critical_path": r["critical_path"], "risky_orders": len(risky)}})
