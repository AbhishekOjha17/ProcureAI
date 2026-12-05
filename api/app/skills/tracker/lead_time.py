"""tracker.lead_time: an honest P10 / P50 / P90 arrival range for each open order.

Method (plain Monte Carlo, numpy only):
  1. slip = actual_days - promised_days from the vendor's past deliveries of the same kind of item
     (falls back to all of the vendor's rows, then to the whole market, if there are too few rows)
  2. shrink toward the market: resample from the vendor with prob n/(n+8), else from the market
  3. add live signals (a hedging last reply, the belief_slip already held for the order)
  4. 5,000 samples -> P10 / P50 / P90 dates, chance of arriving after need_by
"""
from __future__ import annotations

import uuid
from datetime import date, timedelta

import numpy as np
from pydantic import BaseModel, Field

from app.db import ledger
from app.harness.core import Envelope, SkillContext, Source, skill
from app.jobs import clock
from app.skills.tracker.skills import po_state

N_SAMPLES = 5000
MIN_ROWS = 6          # fewer rows than this -> fall back one level
SHRINK = 8            # weight on vendor rows = n / (n + SHRINK)
METHOD = "Monte Carlo over the vendor's past deliveries (synthetic history)"


class LeadTimeIn(BaseModel):
    po_id: str | None = Field(default=None, description="One purchase order id; leave empty for all open orders")


def item_kind(item: str) -> str:
    t = item.lower()
    if "busduct" in t or "bus duct" in t:
        return "busduct"
    if "panel" in t or "apfc" in t:
        return "panel"
    if "mat" in t or "accessor" in t or "glove" in t:
        return "accessory"
    return "switchgear"


def pick_slips(vendor_id, kind: str, rows: list[dict]) -> tuple[np.ndarray, np.ndarray | None, str]:
    """Return (vendor slips, market slips or None, level). rows = all history rows as dicts."""
    slip = lambda r: r["actual_days"] - r["promised_days"]  # noqa: E731
    vk = [slip(r) for r in rows if r["vendor_id"] == vendor_id and r["item_kind"] == kind]
    va = [slip(r) for r in rows if r["vendor_id"] == vendor_id]
    mk = [slip(r) for r in rows if r["item_kind"] == kind] or [slip(r) for r in rows]
    market = np.array(mk, dtype=float) if mk else None
    if len(vk) >= MIN_ROWS:
        return np.array(vk, dtype=float), market, "vendor+kind"
    if len(va) >= MIN_ROWS:
        return np.array(va, dtype=float), market, "vendor"
    if market is not None:
        return market, None, "market"
    return np.zeros(1), None, "none"


def sample_slips(vendor: np.ndarray, market: np.ndarray | None, rng: np.random.Generator, n: int) -> np.ndarray:
    """Draw n slips: from the vendor with prob w = n_rows/(n_rows+8), otherwise from the market."""
    own = rng.choice(vendor, size=n)
    if market is None:
        return own
    w = len(vendor) / (len(vendor) + SHRINK)
    return np.where(rng.random(n) < w, own, rng.choice(market, size=n))


def coverage(rows: list[dict], vendor_id) -> float | None:
    """Leave-one-out: share of this vendor's past deliveries that fell inside the P10-P90 band
    we would have predicted without that delivery."""
    own = [i for i, r in enumerate(rows) if r["vendor_id"] == vendor_id]
    hit = 0
    for i in own:
        r = rows[i]
        rest = rows[:i] + rows[i + 1:]
        v, m, _ = pick_slips(vendor_id, r["item_kind"], rest)
        s = sample_slips(v, m, np.random.default_rng(i + 1), 1000)
        lo, hi = np.percentile(s, [10, 90])
        hit += lo <= r["actual_days"] - r["promised_days"] <= hi
    return round(hit / len(own), 2) if own else None


def _fmt(d: date) -> str:
    return f"{d.day} {d.strftime('%b')}"


@skill(id="tracker.lead_time", input=LeadTimeIn, label="simulated", handoff_below=0.0,
       description="Honest arrival range (P10 / P50 / P90 dates and chance of being late) for open purchase orders, "
                   "from the vendor's own delivery history instead of the single promised date.")
async def lead_time(ctx: SkillContext, inp: LeadTimeIn) -> Envelope:
    if inp.po_id:
        po_rows = await ctx.conn.fetch("SELECT id FROM purchase_orders WHERE id=$1", uuid.UUID(inp.po_id))
    else:
        po_rows = await ctx.conn.fetch("SELECT id FROM purchase_orders WHERE status='open' ORDER BY need_by")
    hist = [dict(r) for r in await ctx.conn.fetch(
        "SELECT vendor_id, item_kind, promised_days, actual_days FROM delivery_history ORDER BY delivered_on, id")]
    today = clock.today()
    cov_cache: dict = {}
    orders, claims = [], []
    async with ctx.tracer.span("tracker", "lead_time_monte_carlo") as sp:
        for pr in po_rows:
            po_id = str(pr["id"])
            state, po = await po_state(ctx, po_id)
            short = await ctx.conn.fetchval("SELECT short FROM vendors WHERE id=$1", po["vendor_id"])
            kind = item_kind(po["item"])
            vend, market, level = pick_slips(po["vendor_id"], kind, hist)
            rng = np.random.default_rng(uuid.UUID(po_id).int % (2 ** 32))
            slips = sample_slips(vend, market, rng, N_SAMPLES)

            adjustments = []
            if state["last_reply_hedge"] > 0.5:
                adjustments.append({"why": f"last reply hedged ({state['last_reply_hedge']:.2f})", "days": 2})
            # the history already holds the vendor's usual slip; only add what earlier evidence says BEYOND it
            extra = round(max(0.0, state["belief_slip"] - max(0.0, float(np.median(slips)))), 1) if state["belief_slip"] > 0 else 0
            if extra:
                adjustments.append({"why": "earlier evidence on this order, beyond the usual slip", "days": extra})
            slips = slips + sum(a["days"] for a in adjustments)

            promised: date = po["promised_date"]
            # an order cannot arrive before today
            offsets = np.maximum(slips, (today - promised).days)
            p10, p50, p90 = (int(round(x)) for x in np.percentile(offsets, [10, 50, 90]))
            need_by: date = po["need_by"]
            need_off = (need_by - promised).days
            p_late = round(float((offsets > need_off).mean()), 2)
            exp_late = max(p50 - need_off, 0)

            vk = [r for r in hist if r["vendor_id"] == po["vendor_id"] and r["item_kind"] == kind]
            late_n = sum(r["actual_days"] > r["promised_days"] for r in vk)
            if po["vendor_id"] not in cov_cache:
                cov_cache[po["vendor_id"]] = coverage(hist, po["vendor_id"])
            d10, d50, d90 = (promised + timedelta(days=x) for x in (p10, p50, p90))
            o = {"po_id": po_id, "item": po["item"], "vendor": po["vendor"], "short": short, "kind": kind,
                 "need_by": need_by.isoformat(), "promised": promised.isoformat(),
                 "p10": d10.isoformat(), "p50": d50.isoformat(), "p90": d90.isoformat(),
                 "p_late": p_late, "expected_late_days": exp_late,
                 "history_rows": int(len(vend)), "history_level": level, "adjustments": adjustments,
                 "coverage_p10_p90": cov_cache[po["vendor_id"]],
                 "coverage_label": "simulated on synthetic history",
                 "history_note": (f"on {kind} orders {short} was late {late_n} of {len(vk)} times" if vk
                                  else f"no {kind} history for {short}; used {level} history"),
                 "headline": (f"{po['item']} (vendor {short}) promised {_fmt(promised)} · likely {_fmt(d50)} (P50) · "
                              f"could be {_fmt(d90)} (P90) · {round(p_late * 100)}% chance it arrives after the date we need it")}
            orders.append(o)
            claims.append({"text": f"{po['item']}: {round(p_late * 100)}% chance of arriving after {_fmt(need_by)} (need-by)",
                           "sources": [f"purchase_orders:{po_id}", "delivery_history"]})
            # save for the critical-path skill and Telegram
            await ctx.conn.execute(
                "UPDATE purchase_orders SET state = state || $2::jsonb WHERE id=$1", pr["id"],
                {"lead_p50_slip": p50, "lead_p90_slip": p90, "p_late": p_late})
        sp["decision"] = {"orders": len(orders), "late_orders": sum(o["p_late"] > 0.5 for o in orders)}

    n_late = sum(o["p_late"] > 0.5 for o in orders)
    await ledger.append(ctx.conn, actor_type=ctx.principal.kind, actor_id=ctx.principal.id,
                        event_type="lead_time_forecast", subject="tracker.lead_time",
                        payload={"orders": len(orders), "likely_late": n_late})
    return Envelope(
        result={"orders": orders, "claims": claims, "method": METHOD},
        sources=[Source(kind="row", ref="delivery_history", quote="synthetic delivery history")],
        confidence=0.7 if orders else 0.0, needs_human=n_late > 0,
        reason=f"{n_late} order(s) will probably arrive late" if n_late else None,
        meta={"label": "simulated", "decision": {"orders": len(orders), "likely_late": n_late, "samples": N_SAMPLES}})
