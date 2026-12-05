"""auditor.track_record: our own delivery record for each bidder + a public-web check for red flags (Tavily)."""
from __future__ import annotations

import uuid

from pydantic import BaseModel, Field

from app.db.budget import StorageFull
from app.harness.core import Envelope, SkillContext, Source, skill
from app.integrations import web


class TrackIn(BaseModel):
    package_id: str = Field(description="Package id (uuid)")


async def _classify(ctx: SkillContext, vendor: str, pages: list[dict]) -> list[dict]:
    """LLM decides which results are really about this company and whether they are a red flag."""
    listing = "\n\n".join(f"URL: {p['url']}\nTITLE: {p['title']}\nTEXT: {p['content'][:1200]}" for p in pages)
    prompt = (f"Company: {vendor}\nFor each search result below say if it is really about THIS company (same name, same "
              "business), and whether it reports blacklisting, debarment, fraud or a penalty against it. Use ONLY the "
              "results. Return JSON only: a list of objects with keys relevant (true/false), red_flag (true/false), "
              "summary (one sentence), source_url (one of the URLs below).\n\n" + listing)
    res = await ctx.llm("classify_track_record", [{"role": "user", "content": prompt}], fallback="", max_tokens=900)
    data = None if res.get("fallback_used") else web.parse_json(res.get("text", ""))
    by_url = {p["url"]: p for p in pages}
    if not isinstance(data, list):
        return [{"relevant": None, "red_flag": None, "status": "unreviewed", "summary": p["title"], "source_url": p["url"]}
                for p in pages]
    out = []
    for d in data:
        if isinstance(d, dict) and d.get("source_url") in by_url:    # only URLs we really got
            out.append({"relevant": bool(d.get("relevant")), "red_flag": bool(d.get("relevant")) and bool(d.get("red_flag")),
                        "status": "reviewed", "summary": str(d.get("summary") or "")[:300], "source_url": d["source_url"]})
    return out


@skill(id="auditor.track_record", input=TrackIn, label="sourced", handoff_below=0.0,
       description="For each bidder: our own on-time record and PO history, plus a public-web search for blacklisting, "
                   "debarment, fraud or penalties. 'No public record found' is a valid answer.")
async def track_record(ctx: SkillContext, inp: TrackIn) -> Envelope:
    if not web.configured():
        return Envelope(result=web.not_configured_result(vendors=[], claims=[]), confidence=0.0, needs_human=True,
                        reason="TAVILY_API_KEY not set", meta={"label": "sourced"})
    rows = await ctx.conn.fetch(
        """SELECT v.id, v.name, v.short, v.on_time_rate FROM bids b JOIN vendors v ON v.id=b.vendor_id
           WHERE b.package_id=$1 ORDER BY v.short""", uuid.UUID(inp.package_id))
    if not rows:
        raise ValueError(f"package {inp.package_id} has no bids")
    vendors, claims, sources, any_flag, stored_err = [], [], [], False, None
    for v in rows:
        po = await ctx.conn.fetchrow(
            """SELECT count(*) n, count(*) FILTER (WHERE promised_date < need_by) early FROM purchase_orders WHERE vendor_id=$1""",
            v["id"])
        own = {"on_time_rate": float(v["on_time_rate"]) if v["on_time_rate"] is not None else None,
               "purchase_orders": po["n"], "promised_before_need_by": po["early"]}
        query = f"{v['name']} blacklisted OR debarred OR fraud OR penalty"
        async with ctx.tracer.span("auditor", "web_search", vendor=v["short"]) as sp:
            try:
                pages = web.dedupe_pages(await web.search(query, max_results=5, include_content=True))
            except Exception as e:  # noqa: BLE001
                sp["attrs"]["error"] = str(e)[:120]
                pages = []
        findings = []
        if pages:
            try:
                await web.store_pages(ctx.conn, pages, query=query, job_id=ctx.job_id, step_id=ctx.step_id)
            except StorageFull as e:
                stored_err = str(e)
            findings = await _classify(ctx, v["name"], pages)
        relevant = [f for f in findings if f["relevant"] or f["status"] == "unreviewed"]
        flags = [f for f in findings if f["red_flag"]]
        any_flag = any_flag or bool(flags)
        if flags:
            verdict = "Red flag found in public sources. Check the linked pages."
        elif relevant and findings[0]["status"] == "unreviewed":
            verdict = "Search results found but not reviewed automatically. Read them before relying on this."
        else:
            verdict = "No public record found"
        for f in flags:
            claims.append({"text": f"{v['name']}: {f['summary']}", "sources": [f["source_url"]]})
        sources += [Source(kind="url", ref=f["source_url"], quote=f["summary"][:200]) for f in relevant]
        vendors.append({"vendor": v["name"], "short": v["short"], "own_record": own, "public_search": verdict,
                        "red_flag": bool(flags), "query": query, "findings": relevant})
    return Envelope(
        result={"configured": True, "vendors": vendors, "claims": claims,
                "note": "Public-web check only. 'No public record found' does not prove a clean record."},
        sources=sources, confidence=0.6, needs_human=any_flag,
        reason="Red flag found for at least one vendor. A person must review the sources." if any_flag else stored_err,
        meta={"label": "sourced", "decision": {"vendors": len(vendors), "red_flags": sum(v["red_flag"] for v in vendors)}})
