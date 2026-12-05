"""tracker.alternatives: look up possible equivalent products for a late PO item (Tavily)."""
from __future__ import annotations

from pydantic import BaseModel, Field

from app.db.budget import StorageFull
from app.harness.core import Envelope, SkillContext, Source, skill
from app.integrations import web
from app.skills.tracker.skills import po_state


class AlternativesIn(BaseModel):
    po_id: str = Field(description="Purchase order id (uuid)")
    max_options: int = Field(default=5, ge=1, le=10)


REASON = "An engineer must confirm each option against the spec"


@skill(id="tracker.alternatives", input=AlternativesIn, label="sourced", handoff_below=0.0,
       description="Search the web for products that might replace a late PO item. Results are candidates to check "
                   "against the datasheet, never confirmed as compatible.")
async def alternatives(ctx: SkillContext, inp: AlternativesIn) -> Envelope:
    if not web.configured():
        return Envelope(result=web.not_configured_result(query="", options=[], claims=[]), confidence=0.0,
                        needs_human=True, reason="TAVILY_API_KEY not set", meta={"label": "sourced"})
    _, po = await po_state(ctx, inp.po_id)
    query = f"{po['item']} equivalent manufacturer datasheet India"
    async with ctx.tracer.span("tracker", "web_search") as sp:
        try:
            pages = web.dedupe_pages(await web.search(query, max_results=6, include_content=True))
        except Exception as e:  # noqa: BLE001
            sp["attrs"]["error"] = str(e)[:120]
            pages = []
    base = {"configured": True, "query": query, "item": po["item"], "options": [], "claims": []}
    if not pages:
        return Envelope(result=base, confidence=0.0, needs_human=True, reason="web search returned nothing",
                        meta={"label": "sourced"})
    try:
        await web.store_pages(ctx.conn, pages, query=query, job_id=ctx.job_id, step_id=ctx.step_id)
    except StorageFull as e:
        return Envelope(result=base, confidence=0.0, needs_human=True, reason=str(e), meta={"label": "sourced"})

    listing = "\n\n".join(f"URL: {p['url']}\nTITLE: {p['title']}\nTEXT: {p['content'][:1500]}" for p in pages)
    prompt = (f"We need something that could replace: {po['item']}.\nFrom the search results below, list products from "
              "other makers that look similar. Use ONLY the results. Return JSON only: a list of objects with keys "
              "maker, model, key_specs (short string), source_url (must be one of the URLs below). Do not say anything is "
              "compatible.\n\n" + listing)
    res = await ctx.llm("extract_alternatives", [{"role": "user", "content": prompt}], fallback="", max_tokens=1000)
    data = None if res.get("fallback_used") else web.parse_json(res.get("text", ""))
    if isinstance(data, list):
        items = [d for d in data if isinstance(d, dict)]
    else:   # fallback: show the pages themselves
        items = [{"maker": web.domain(p["url"]), "model": p["title"], "key_specs": "", "source_url": p["url"]} for p in pages]
    urls = {p["url"] for p in pages}
    options = [{"maker": str(i.get("maker") or ""), "model": str(i.get("model") or ""),
                "key_specs": str(i.get("key_specs") or ""), "source_url": i["source_url"],
                "status": "candidate to check against the datasheet"}
               for i in items if i.get("source_url") in urls][:inp.max_options]
    claims = [{"text": f"{o['maker']} {o['model']} is a candidate to check against the datasheet", "sources": [o["source_url"]]}
              for o in options]
    base.update({"options": options, "claims": claims, "pages_stored": len(pages)})
    return Envelope(result=base, sources=[Source(kind="url", ref=p["url"], quote=p["title"]) for p in pages],
                    confidence=0.5 if options else 0.0, needs_human=True, reason=REASON,
                    meta={"label": "sourced", "decision": {"query": query, "options": len(options)}})
