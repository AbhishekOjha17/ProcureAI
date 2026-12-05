"""tracker.price_check: is a vendor's claimed price rise in line with the public price index (FRED)?"""
from __future__ import annotations

import json
import uuid
from typing import Literal

import httpx
from pydantic import BaseModel, Field

from app.config import settings
from app.harness.core import Envelope, SkillContext, Source, skill
from app.integrations import sandbox

FRED_URL = "https://api.stlouisfed.org/fred/series/observations"
# Series ids checked on fred.stlouisfed.org (all monthly producer price indexes, not seasonally adjusted)
SERIES = {
    "switchgear": ("PCU335313335313", "PPI: Switchgear and Switchboard Apparatus Manufacturing"),
    "copper": ("PCU331420331420", "PPI: Copper Rolling, Drawing, Extruding, and Alloying"),
    "aluminium": ("PCU331313331313", "PPI: Alumina Refining and Primary Aluminum Production"),
    "steel": ("WPU101", "PPI: Iron and Steel"),
}
_transport: httpx.AsyncBaseTransport | None = None   # tests inject a MockTransport here

# Script that runs in the sandbox: same maths as pct_change() below
SCRIPT = '''import json
obs = json.load(open("/home/user/input/obs.json"))
months = json.load(open("/home/user/input/params.json"))["months"]
obs = sorted(obs, key=lambda o: o["date"])
last, first = obs[-1], obs[-1 - months]
pct = (last["value"] / first["value"] - 1) * 100
json.dump({"pct": round(pct, 2), "from": first, "to": last}, open("/home/user/output/result.json", "w"))
print("index change", round(pct, 2))
'''


class PriceCheckIn(BaseModel):
    claimed_increase_pct: float = Field(description="Price increase the vendor claims, in percent")
    months: int = Field(default=6, ge=1, le=36, description="Look-back window in months")
    index: Literal["switchgear", "copper", "aluminium", "steel"] = "switchgear"
    po_id: str | None = Field(default=None, description="Optional purchase order the claim is about")


def pct_change(obs: list[dict], months: int) -> dict:
    obs = sorted(obs, key=lambda o: o["date"])
    last, first = obs[-1], obs[-1 - months]
    return {"pct": round((last["value"] / first["value"] - 1) * 100, 2), "from": first, "to": last}


async def fetch_observations(series_id: str, months: int) -> list[dict]:
    """Newest `months`+1 monthly points (missing '.' values dropped), oldest first."""
    params = {"series_id": series_id, "api_key": settings().fred_api_key, "file_type": "json",
              "sort_order": "desc", "limit": months + 6}
    async with httpx.AsyncClient(timeout=30, transport=_transport) as c:
        r = await c.get(FRED_URL, params=params)
        r.raise_for_status()
    out = []
    for o in r.json().get("observations", []):
        try:
            out.append({"date": o["date"], "value": float(o["value"])})
        except (ValueError, KeyError):
            continue            # "." means no value that month
    out.sort(key=lambda o: o["date"])
    return out


@skill(id="tracker.price_check", input=PriceCheckIn, label="measured", handoff_below=0.0,
       description="Compare a vendor's claimed price increase with the public producer price index (FRED) over the same "
                   "months. Flags claims that run well above the market.")
async def price_check(ctx: SkillContext, inp: PriceCheckIn) -> Envelope:
    if not settings().fred_api_key:
        return Envelope(result={"configured": False, "message": "No public price index available"}, confidence=0.0,
                        needs_human=True, reason="FRED_API_KEY not set", meta={"label": "measured"})
    sid, title = SERIES[inp.index]
    try:
        async with ctx.tracer.span("tracker", "fred_fetch") as sp:
            obs = await fetch_observations(sid, inp.months)
            sp["attrs"]["points"] = len(obs)
    except (httpx.HTTPError, ValueError) as e:       # message only names the error type: the URL holds the key
        return Envelope(result={"configured": True, "series": sid, "error": type(e).__name__}, confidence=0.0,
                        needs_human=True, reason=f"FRED request failed ({type(e).__name__})", meta={"label": "measured"})
    if len(obs) < inp.months + 1:
        return Envelope(result={"configured": True, "series": sid, "points": len(obs)}, confidence=0.0,
                        needs_human=True, reason="not enough index data for that window", meta={"label": "measured"})
    obs = obs[-(inp.months + 1):]

    computed_in, calc = "local", None
    if sandbox.configured() or sandbox._backend is not sandbox._e2b_backend:
        run = await sandbox.run_python(
            SCRIPT, files={"obs.json": json.dumps(obs).encode(), "params.json": json.dumps({"months": inp.months}).encode()},
            timeout_s=30, conn=ctx.conn, job_id=ctx.job_id, step_id=ctx.step_id, skill_id="tracker.price_check")
        res = run["outputs"].get("result.json")
        if run["exit_code"] == 0 and isinstance(res, dict) and "pct" in res:
            calc, computed_in = res, "sandbox"
    if calc is None:
        calc = pct_change(obs, inp.months)

    idx, claim = calc["pct"], inp.claimed_increase_pct
    gap = round(claim - idx, 1)
    word = "above" if gap >= 0 else "below"
    verdict = (f"Claim {claim:+.1f}% vs index {idx:+.1f}% over {inp.months} months: "
               f"claim is {abs(gap):.1f} points {word} the market")
    flagged = gap > 3
    ref = f"https://fred.stlouisfed.org/series/{sid}"
    src = [Source(kind="url", ref=ref, quote=f"{calc['from']['date']} {calc['from']['value']} -> {calc['to']['date']} {calc['to']['value']}")]
    result = {"configured": True, "verdict": verdict, "claimed_pct": claim, "index_pct": idx, "gap_points": gap,
              "index": inp.index, "series_id": sid, "series_title": title, "months": inp.months,
              "from": calc["from"], "to": calc["to"], "computed_in": computed_in, "flagged": flagged,
              "claims": [{"text": verdict, "sources": [s.model_dump() for s in src]}]}
    if inp.po_id:
        po = await ctx.conn.fetchrow("SELECT item FROM purchase_orders WHERE id=$1", uuid.UUID(inp.po_id))
        if po:
            result["po"] = {"id": inp.po_id, "item": po["item"]}
            src.append(Source(kind="row", ref=f"purchase_orders:{inp.po_id}"))
    return Envelope(result=result, sources=src, confidence=0.9, needs_human=flagged,
                    reason=(f"Claim is {gap:.1f} points above the public index" if flagged else None),
                    meta={"label": "measured", "decision": {"index": inp.index, "claimed": claim, "index_pct": idx,
                                                             "gap": gap, "computed_in": computed_in}})
