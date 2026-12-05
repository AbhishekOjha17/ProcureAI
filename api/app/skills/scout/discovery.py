"""scout.vendor_discovery: find candidate vendors for a package on the public web (Tavily)."""
from __future__ import annotations

from pydantic import BaseModel, Field

from app.db.budget import StorageFull
from app.harness.core import Envelope, SkillContext, Source, skill
from app.integrations import web
from app.skills.auditor.skills import load_package


class DiscoveryIn(BaseModel):
    package_id: str = Field(description="Package id (uuid)")
    region: str = Field(default="Rajasthan, India", description="Where to look for vendors")
    max_candidates: int = Field(default=8, ge=1, le=20)


def _fallback(pages: list[dict]) -> list[dict]:
    return [{"name": p["title"] or web.domain(p["url"]), "website": web.domain(p["url"]), "city": "",
             "why": "listed in search result", "source_url": p["url"]} for p in pages]


async def _extract_vendors(ctx: SkillContext, pages: list[dict], package: str, limit: int) -> tuple[list[dict], bool]:
    """Ask the LLM for vendors found in these pages only. Returns (items, used_llm)."""
    listing = "\n\n".join(f"URL: {p['url']}\nTITLE: {p['title']}\nTEXT: {p['content'][:1500]}" for p in pages)
    prompt = (f"Below are web search results. List companies that make or supply: {package}.\n"
              "Use ONLY the results below. Return JSON only: a list of objects with keys "
              "name, website, city, why (one short sentence), source_url (must be one of the URLs below).\n\n" + listing)
    res = await ctx.llm("extract_vendors", [{"role": "user", "content": prompt}], fallback="", max_tokens=1200)
    data = None if res.get("fallback_used") else web.parse_json(res.get("text", ""))
    if not isinstance(data, list):
        return _fallback(pages)[:limit], False
    return [d for d in data if isinstance(d, dict)], True


@skill(id="scout.vendor_discovery", input=DiscoveryIn, label="sourced", handoff_below=0.5,
       description="Search the public web for vendors that could bid on a package. Every candidate links to the page "
                   "it came from. Candidates are leads to check, not approved vendors.")
async def vendor_discovery(ctx: SkillContext, inp: DiscoveryIn) -> Envelope:
    if not web.configured():
        return Envelope(result=web.not_configured_result(queries=[], candidates=[], pages_stored=0, claims=[]),
                        confidence=0.0, needs_human=True, reason="TAVILY_API_KEY not set", meta={"label": "sourced"})
    data = await load_package(ctx, inp.package_id)
    pkg = data["package"]
    # fixed query templates; the RFQ text stays out of the search
    queries = [f"{pkg['name']} manufacturer {inp.region}",
               f"{pkg['name']} supplier {inp.region}",
               f"{pkg['name']} vendors list {inp.region} contact"]
    pages: list[dict] = []
    async with ctx.tracer.span("scout", "web_search") as sp:
        for q in queries:
            try:
                pages += await web.search(q, max_results=5, include_content=True)
            except Exception as e:  # noqa: BLE001  one failed query should not kill the rest
                sp["attrs"].setdefault("errors", []).append(str(e)[:120])
        pages = web.dedupe_pages(pages)
        sp["attrs"]["pages"] = len(pages)
    if not pages:
        return Envelope(result={"configured": True, "queries": queries, "candidates": [], "pages_stored": 0, "claims": []},
                        confidence=0.0, needs_human=True, reason="web search returned nothing",
                        meta={"label": "sourced", "decision": {"queries": queries, "found": 0}})
    try:
        await web.store_pages(ctx.conn, pages, query=" | ".join(queries), job_id=ctx.job_id, step_id=ctx.step_id)
    except StorageFull as e:
        return Envelope(result={"configured": True, "queries": queries, "candidates": [], "pages_stored": 0, "claims": []},
                        confidence=0.0, needs_human=True, reason=str(e), meta={"label": "sourced"})

    items, used_llm = await _extract_vendors(ctx, pages, pkg["name"], inp.max_candidates)
    by_url = {p["url"]: p for p in pages}
    candidates, seen = [], set()
    for it in items:
        url, name = it.get("source_url"), str(it.get("name") or "").strip()
        if url not in by_url or not name or name.lower() in seen:     # drop invented URLs and duplicates
            continue
        seen.add(name.lower())
        candidates.append({"name": name, "website": str(it.get("website") or ""), "city": str(it.get("city") or ""),
                           "why": str(it.get("why") or ""), "source_url": url,
                           "sources": [{"url": url, "title": by_url[url]["title"]}]})
        if len(candidates) >= inp.max_candidates:
            break
    for c in candidates:
        await ctx.conn.execute(
            """INSERT INTO vendor_candidates (package_id, job_id, name, website, city, why, sources)
               VALUES ($1,$2,$3,$4,$5,$6,$7)""",
            data["package"]["id"], ctx.job_id, c["name"], c["website"], c["city"], c["why"], c["sources"])
    claims = [{"text": f"{c['name']} supplies {pkg['name']} (per the linked page)", "sources": [c["source_url"]]}
              for c in candidates]
    return Envelope(
        result={"configured": True, "queries": queries, "candidates": candidates, "pages_stored": len(pages),
                "used_llm": used_llm, "claims": claims,
                "note": "Leads from public web pages. Check each one before inviting it to bid."},
        sources=[Source(kind="url", ref=p["url"], quote=p["title"]) for p in pages],
        confidence=0.6 if candidates else 0.0, needs_human=False,
        meta={"label": "sourced", "decision": {"queries": queries, "found": len(candidates)}})
