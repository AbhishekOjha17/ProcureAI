"""conductor.analyze: the agent writes its own Python script, runs it in the sandbox, and reports the answer."""
from __future__ import annotations

import json

from app.skills.conductor.chartkit import RULES
import re
import uuid
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

from app.harness.core import Envelope, SkillContext, Source, skill
from app.integrations import sandbox

MAX_ROWS = 5000
PRICE_COLS = {"unit_price", "amount", "amount_inr"}

QUERIES = {
    "bid_lines": """SELECT v.short vendor_short, v.name vendor, bl.line_no, bl.item_code, bl.description, bl.kind, bl.qty,
                           bl.unit, bl.unit_price, bl.qty*bl.unit_price AS amount, bl.status
                    FROM bid_lines bl JOIN bids b ON b.id=bl.bid_id JOIN vendors v ON v.id=b.vendor_id
                    {where} ORDER BY v.short, bl.line_no LIMIT $2""",
    "purchase_orders": """SELECT v.short vendor_short, v.name vendor, p.item, p.amount_inr, p.need_by, p.promised_date,
                                 p.criticality, p.status
                          FROM purchase_orders p JOIN vendors v ON v.id=p.vendor_id {where} ORDER BY p.need_by LIMIT $2""",
    "vendor_messages": """SELECT v.short vendor_short, v.name vendor, m.direction, m.body, m.hedge, m.at
                          FROM vendor_messages m JOIN vendors v ON v.id=m.vendor_id {where} ORDER BY m.at LIMIT $2""",
}
WHERE = {"bid_lines": "WHERE b.package_id=$1", "purchase_orders": "WHERE p.package_id=$1",
         "vendor_messages": "WHERE m.package_id=$1"}


class AnalyzeIn(BaseModel):
    question: str = Field(description="What to work out from the data, in plain words")
    dataset: Literal["bid_lines", "purchase_orders", "vendor_messages"] = "bid_lines"
    package_id: str | None = Field(default=None, description="Limit to one package (uuid)")


def _plain(v):
    if isinstance(v, Decimal):
        return float(v)
    return v if isinstance(v, (int, float, str, bool)) or v is None else str(v)


async def load_rows(ctx: SkillContext, inp: AnalyzeIn) -> list[dict]:
    # $1 = package id (NULL means all packages), $2 = row cap
    sql = QUERIES[inp.dataset].format(where=WHERE[inp.dataset] if inp.package_id else "WHERE $1::uuid IS NULL")
    pid = uuid.UUID(inp.package_id) if inp.package_id else None
    rows = [{k: _plain(v) for k, v in r.items()} for r in await ctx.conn.fetch(sql, pid, MAX_ROWS)]
    # role data scope: hidden vendor prices means no price columns leave the database
    rid = ctx.principal.role_id
    if rid:
        scope = await ctx.conn.fetchval("SELECT value FROM role_data_scopes WHERE role_id=$1 AND scope='vendor_prices'",
                                        uuid.UUID(rid))
        if scope == "hidden":
            rows = [{k: v for k, v in r.items() if k not in PRICE_COLS} for r in rows]
    return rows


def fallback_script(dataset: str, columns: list[str]) -> str:
    """Plain script used when the LLM is unavailable: totals per vendor, or counts per vendor."""
    if dataset == "bid_lines" and "amount" in columns:
        body = '''totals = {}
for r in rows:
    if r.get("status") == "included" and r.get("amount") is not None:
        totals[r["vendor_short"]] = totals.get(r["vendor_short"], 0) + r["amount"]
table = [{"vendor": k, "total_included": round(v, 2)} for k, v in sorted(totals.items())]
answer = "Included line total per vendor: " + ", ".join(f"{t['vendor']} = {t['total_included']}" for t in table)
'''
    else:
        body = '''counts = {}
for r in rows:
    counts[r["vendor_short"]] = counts.get(r["vendor_short"], 0) + 1
table = [{"vendor": k, "rows": v} for k, v in sorted(counts.items())]
answer = "Rows per vendor: " + ", ".join(f"{t['vendor']} = {t['rows']}" for t in table)
'''
    return ('import json\nrows = json.load(open("/home/user/input/data.json"))\n' + body +
            'json.dump({"answer": answer, "table": table[:50]}, open("/home/user/output/result.json", "w"))\n'
            'print(answer)\n')


def strip_fences(text: str) -> str:
    m = re.search(r"```(?:python|py)?\s*\n(.*?)```", text, re.S)
    return (m.group(1) if m else text).strip()


def _prompt(inp: AnalyzeIn, rows: list[dict], prev: tuple[str, str] | None) -> list[dict]:
    cols = list(rows[0].keys()) if rows else []
    msg = (f"Write a Python script that answers this question about the data: {inp.question}\n\n"
           f"Rules: read /home/user/input/data.json (a list of dicts, {len(rows)} rows). pandas and matplotlib are available. "
           "No network, no installs. Write /home/user/output/result.json with keys \"answer\" (short string) and "
           "\"table\" (list of dicts, at most 50 rows). Optionally save a chart to /home/user/output/chart.png. "
           "Print nothing secret. In the answer, write money the Indian way with the rupee sign and lakh or crore "
           "(for example \"₹1.81 Cr\" or \"₹36.4 L\"), never raw numbers like 14458930.0. "
           "Reply with the script only, no explanation.\n\n" + RULES + "\n\n"
           f"Columns: {cols}\nSample rows: {json.dumps(rows[:3], default=str)}")
    if prev:
        msg += f"\n\nYour previous script needs a fix.\nScript:\n{prev[0][:6000]}\nProblem:\n{prev[1][-2000:]}\nFix it."
    return [{"role": "system", "content": "You write short, correct Python data-analysis scripts."},
            {"role": "user", "content": msg}]


def _kit_ok(script: str) -> bool:
    """A chart, if any, must come from the house chart kit (money formatting, orientation, colours)."""
    draws = "plt." in script or "matplotlib" in script
    return "cc_chart" in script or not draws


def _good(run: dict) -> bool:
    r = run["outputs"].get("result.json")
    return run["exit_code"] == 0 and isinstance(r, dict) and isinstance(r.get("answer"), str) and isinstance(r.get("table"), list)


@skill(id="conductor.analyze", input=AnalyzeIn, label="demo", handoff_below=0.0,
       description="Answer a data question by writing a Python script, running it in an isolated cloud sandbox and "
                   "returning the answer, a table and an optional chart. Honours the role's price visibility.")
async def analyze(ctx: SkillContext, inp: AnalyzeIn) -> Envelope:
    from app.skills.conductor.chartkit import CHARTKIT_SRC, pick_dataset
    dataset, switch_note = pick_dataset(inp.question, inp.dataset)
    inp = inp.model_copy(update={"dataset": dataset})
    rows = await load_rows(ctx, inp)
    columns = list(rows[0].keys()) if rows else []
    files = {"data.json": json.dumps(rows).encode(), "cc_chart.py": CHARTKIT_SRC.encode()}
    src = [Source(kind="row", ref=f"dataset:{inp.dataset}")]
    attempts, script, run, prev, best = 0, "", None, None, None
    async with ctx.tracer.span("conductor", "analysis_script") as sp:
        for attempt in range(2):
            attempts += 1
            script = ""
            if attempt == 0 or prev:
                res = await ctx.llm("write_analysis_script", _prompt(inp, rows, prev), fallback="", max_tokens=1500)
                if not res.get("fallback_used") and res.get("text"):
                    script = strip_fences(res["text"])
            if not script:
                script = fallback_script(inp.dataset, columns)
            run = await sandbox.run_python(script, files=files, timeout_s=60, conn=ctx.conn, job_id=ctx.job_id,
                                           step_id=ctx.step_id, skill_id="conductor.analyze")
            if run["backend"] == "unavailable":
                break
            if _good(run):
                best = (script, run)
                if _kit_ok(script):
                    break
                prev = (script, "The chart was drawn with matplotlib directly. Draw it with cc_chart exactly as the rules say; "
                                "keep the same answer and table.")
                continue
            prev = (script, run["stderr"])
        if best and not _good(run):          # a second try that broke never replaces a first one that worked
            script, run = best
        sp["decision"] = {"dataset": inp.dataset, "rows": len(rows), "attempts": attempts, "exit_code": run["exit_code"]}
    decision = {"dataset": inp.dataset, "rows": len(rows), "attempts": attempts, "exit_code": run["exit_code"]}

    if run["backend"] == "unavailable":
        return Envelope(result={"configured": False, "answer": None, "table": [], "script": script, "run_id": run["run_id"], "note": switch_note,
                                "artifact_ids": [], "expires_at": None, "stdout_tail": run["stderr"][-500:]},
                        sources=src, confidence=0.0, needs_human=True, reason="E2B_API_KEY not set",
                        meta={"label": "demo", "decision": decision})
    ok = _good(run)
    result_json = run["outputs"].get("result.json") if ok else None
    artifact_ids, expires = [], None
    if run["outputs"]:
        artifact_ids = await sandbox.save_artifacts(ctx.conn, run["outputs"], run_id=run["run_id"],
                                                    job_id=ctx.job_id, step_id=ctx.step_id)
        expires = await ctx.conn.fetchval("SELECT min(expires_at) FROM work_artifacts WHERE id = ANY($1::uuid[])",
                                          [uuid.UUID(i) for i in artifact_ids])
    result = {"configured": True, "answer": result_json["answer"] if ok else None,
              "table": result_json["table"][:50] if ok else [], "script": script, "run_id": run["run_id"],
              "artifact_ids": artifact_ids, "expires_at": expires.isoformat() if expires else None,
              "stdout_tail": (run["stdout"] or run["stderr"])[-500:], "dataset": inp.dataset, "note": switch_note}
    if ok:
        result["claims"] = [{"text": result_json["answer"], "sources": [s.model_dump() for s in src]}]
    return Envelope(result=result, sources=src, confidence=0.7 if ok else 0.0, needs_human=not ok,
                    reason=None if ok else "the script failed twice; see stdout_tail", meta={"label": "demo", "decision": decision})
