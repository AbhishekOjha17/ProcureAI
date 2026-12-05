"""Web search + page extraction through Tavily (plain httpx, no SDK). Nothing else touches the web.

Docs: POST https://api.tavily.com/search and /extract, header "Authorization: Bearer <key>".
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import httpx

from app.config import settings
from app.db import budget

BASE = "https://api.tavily.com"
MAX_CONTENT = 20_000


class WebNotConfigured(Exception):
    pass


def _key() -> str:
    return settings().tavily_api_key


def configured() -> bool:
    return bool(_key())


def _client() -> httpx.AsyncClient:
    # one place that builds the client, so tests can swap in a MockTransport
    return httpx.AsyncClient(timeout=30)


def domain(url: str) -> str:
    host = urlparse(url).netloc.lower()
    return host[4:] if host.startswith("www.") else host


async def _post(path: str, body: dict) -> dict:
    if not configured():
        raise WebNotConfigured("TAVILY_API_KEY not set")
    async with _client() as c:
        r = await c.post(f"{BASE}{path}", json=body, headers={"Authorization": f"Bearer {_key()}"})
    if r.status_code >= 400:
        # status only: never echo headers or the key
        raise RuntimeError(f"Tavily {path} failed with HTTP {r.status_code}")
    return r.json()


async def search(query: str, *, max_results: int = 5, include_content: bool = True) -> list[dict]:
    """Returns [{url, title, content, score}]. content is the full page text when include_content, else the snippet."""
    body: dict = {"query": query, "max_results": max_results, "search_depth": "basic"}
    if include_content:
        body["include_raw_content"] = "text"
    data = await _post("/search", body)
    out = []
    for r in data.get("results", []):
        text = (r.get("raw_content") if include_content else None) or r.get("content") or ""
        out.append({"url": r.get("url", ""), "title": r.get("title") or "", "content": text[:MAX_CONTENT],
                    "score": float(r.get("score") or 0)})
    return [r for r in out if r["url"]]


async def extract(urls: list[str]) -> list[dict]:
    """Returns [{url, content}] for the URLs Tavily could read (failures are skipped)."""
    out: list[dict] = []
    for i in range(0, len(urls), 20):           # the API takes at most 20 URLs per call
        data = await _post("/extract", {"urls": urls[i:i + 20], "format": "text"})
        out += [{"url": r["url"], "content": (r.get("raw_content") or "")[:MAX_CONTENT]} for r in data.get("results", [])]
    return out


async def store_pages(conn, pages: list[dict], *, query: str, job_id=None, step_id=None) -> list:
    """Save pages in web_pages (they expire after web_ttl_hours). Raises budget.StorageFull when the DB is over budget."""
    if not pages:
        return []
    total = sum(len((p.get("content") or "").encode()) for p in pages)
    await budget.ensure_room(conn, total)
    expires = datetime.now(timezone.utc) + timedelta(hours=settings().web_ttl_hours)
    ids = []
    for p in pages:
        content = p.get("content") or ""
        ids.append(await conn.fetchval(
            """INSERT INTO web_pages (job_id, step_id, query, url, title, content, bytes, expires_at)
               VALUES ($1,$2,$3,$4,$5,$6,$7,$8) RETURNING id""",
            job_id, step_id, query, p["url"], p.get("title") or "", content, len(content.encode()), expires))
    return ids


# ---- small helpers shared by the web skills
def parse_json(text: str):
    """Parse LLM output that should be JSON. Strips ``` fences. Returns None if it can't be parsed."""
    t = (text or "").strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    for cand in (t, *re.findall(r"(\[.*\]|\{.*\})", t, flags=re.S)):
        try:
            return json.loads(cand)
        except (ValueError, TypeError):
            continue
    return None


def dedupe_pages(pages: list[dict]) -> list[dict]:
    seen, out = set(), []
    for p in pages:
        if p["url"] not in seen:
            seen.add(p["url"]); out.append(p)
    return out


def not_configured_result(**extra) -> dict:
    return {"configured": False, **extra}
