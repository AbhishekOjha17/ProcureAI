"""Tracker agent: next_action (real, PPO) + labelled stubs for the rest."""
from __future__ import annotations

import uuid

from pydantic import BaseModel, Field

from app.harness.core import Envelope, SkillContext, Source, skill
from app.jobs import clock
from app.models.runtime import models, rule_based_action


class PoIn(BaseModel):
    po_id: str = Field(description="Purchase order id (uuid)")


async def po_state(ctx: SkillContext, po_id: str) -> tuple[dict, dict]:
    po = await ctx.conn.fetchrow(
        """SELECT p.*, v.name vendor, v.on_time_rate FROM purchase_orders p JOIN vendors v ON v.id=p.vendor_id WHERE p.id=$1""",
        uuid.UUID(po_id))
    if po is None:
        raise ValueError(f"PO {po_id} not found")
    st = po["state"] or {}
    last_in = await ctx.conn.fetchrow(
        "SELECT at, hedge FROM vendor_messages WHERE po_id=$1 AND direction='in' ORDER BY at DESC LIMIT 1", po["id"])
    today = clock.today()
    days_since = (clock.now() - last_in["at"]).days if last_in else int(st.get("days_since_reply", 7))
    state = {
        "days_to_need": (po["need_by"] - today).days,
        "days_to_promise": (po["promised_date"] - today).days,
        "belief_slip": float(st.get("belief_slip", 0)),
        "vendor_on_time_rate": float(po["on_time_rate"] or 0.8),
        "days_since_reply": float(days_since),
        "followups_sent": float(st.get("followups_sent", 0)),
        "escalated": float(st.get("escalated", 0)),
        "alt_ready": float(st.get("alt_ready", 0)),
        "alt_lead_days": float(st.get("alt_lead_days", 0)),
        "expedite_fee": float(po["expedite_fee_share"]),
        "criticality": float(po["criticality"]),
        "last_reply_hedge": float(last_in["hedge"]) if last_in and last_in["hedge"] is not None else float(st.get("last_reply_hedge", 0.2)),
    }
    return state, dict(po)


@skill(id="tracker.next_action", input=PoIn, label="simulated", handoff_below=0.0,
       description="Rank the 7 possible moves on a late-risk purchase order with the trained PPO policy, next to the "
                   "rule-based baseline. Moves that cost money or need a person always go to a human.")
async def next_action(ctx: SkillContext, inp: PoIn) -> Envelope:
    m = models()
    state, po = await po_state(ctx, inp.po_id)
    rules = rule_based_action(state)
    if m.policy is None:
        return Envelope(result={"state": state, "rule_based": rules, "ppo": None}, confidence=0.0, needs_human=True,
                        reason="policy model not loaded; showing the rule-based choice only", meta={"label": "simulated"})
    async with ctx.tracer.span("model", "ppo_policy") as sp:
        ranked = m.policy.rank(state)
        sp["decision"] = {"question": f"What should we do today about {po['item']}?", "options": ranked,
                          "chosen": ranked[0]["action"], "rule_based": rules}
    top = ranked[0]
    metrics = {r["policy"]: r for r in m.policy.metrics.get("table", [])}
    return Envelope(
        result={"po": {"id": str(po["id"]), "item": po["item"], "vendor": po["vendor"]}, "state": state,
                "ppo": ranked, "chosen": top["action"], "rule_based": rules, "agree": rules == top["action"],
                "policy_card": {"label": "simulated", "ppo_on_time": metrics.get("ppo", {}).get("on_time_rate"),
                                "rules_on_time": metrics.get("rule_based", {}).get("on_time_rate")}},
        sources=[Source(kind="row", ref=f"purchase_orders:{po['id']}"),
                 Source(kind="model", ref="models/next_action/next_action.onnx", quote="PPO policy, trained in simulation")],
        confidence=top["probability"], needs_human=top["needs_human"],
        reason=(f"Policy suggests '{top['action']}', which needs a person." if top["needs_human"] else None),
        meta={"label": "simulated", "proposal": {"action": top["action"], "payload": {"po_id": str(po["id"])}}
              if top["needs_human"] or top["action"].startswith("follow_up") else None,
              "decision": {"chosen": top["action"], "p": top["probability"], "rule_based": rules}})


def _stub(sid: str, desc: str, model=PoIn):
    @skill(id=sid, input=model, status="stub", label="demo", handoff_below=0.0, description=desc + " (Round 1: stub)")
    async def _f(ctx: SkillContext, inp) -> Envelope:
        return Envelope(result={"demo": True, "message": f"{sid} is a Round 2 skill; this is a labelled placeholder."},
                        confidence=0.0, needs_human=True, reason="stub skill", meta={"label": "demo"})
    return _f


class AnyIn(BaseModel):
    query: str = ""


_stub("tracker.followups", "Send routine follow-ups within policy and read vendor replies")
_stub("tracker.critical_items", "Rank items by schedule slack using the critical path", AnyIn)
_stub("tracker.lead_time", "Estimate a P10/P50/P90 lead time from market backlog and the vendor's history")
_stub("tracker.price_check", "Compare a claimed price rise with the public price index over the same months", AnyIn)
_stub("tracker.alternatives", "List registry models that meet every must-have rule for a late item")
_stub("scout.spec_funnel", "Turn spec clauses into rules and count how many makers survive each one", AnyIn)
_stub("scout.vendor_discovery", "Find candidate vendors from public award records", AnyIn)
_stub("receiver.arrival_check", "Read a nameplate photo and compare it with the promises", AnyIn)
_stub("receiver.close_loop", "Update promises and vendor stats after delivery", AnyIn)
