"""Web skills with Tavily mocked (no network). DB tests need DATABASE_URL and `python -m seed.load` done first."""
import json
import os

import httpx
import pytest
import pytest_asyncio

from app.harness.core import SYSTEM, SkillContext, Tracer
from app.integrations import web

HAS_DB = bool(os.environ.get("DATABASE_URL"))
needs_db = pytest.mark.skipif(not HAS_DB, reason="DATABASE_URL not set")

FAKE = {"results": [
    {"url": "https://www.acme-panels.in/lt", "title": "Acme Panels", "content": "LT switchgear maker in Jaipur", "raw_content": "x" * 30000, "score": 0.9},
    {"url": "https://bolt.example/about", "title": "Bolt Electricals", "content": "Panel builders, Kota", "score": 0.7},
]}


def mock_tavily(monkeypatch, calls=None):
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.headers["authorization"] == "Bearer tvly-test"
        if calls is not None:
            calls.append(json.loads(req.content))
        return httpx.Response(200, json=FAKE)
    monkeypatch.setattr(web, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(web, "_key", lambda: "tvly-test")


async def fake_ctx(conn, text):
    ctx = SkillContext(conn, SYSTEM, Tracer(conn, None, None))
    async def llm(task, messages, **kw):
        return {"text": text, "fallback_used": False}
    ctx.llm = llm
    return ctx


@pytest_asyncio.fixture
async def conn():
    import asyncpg
    c = await asyncpg.connect(os.environ["DATABASE_URL"])
    await c.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")
    yield c
    await c.close()


@pytest.mark.asyncio
async def test_domain_and_parse_json():
    assert web.domain("https://www.Acme.in/x") == "acme.in"
    assert web.parse_json('```json\n[{"a": 1}]\n```') == [{"a": 1}]
    assert web.parse_json("not json") is None


@pytest.mark.asyncio
async def test_search_truncates_and_extract(monkeypatch):
    calls = []
    mock_tavily(monkeypatch, calls)
    res = await web.search("q", max_results=2)
    assert len(res) == 2 and len(res[0]["content"]) == 20000 and res[1]["content"].startswith("Panel")
    assert calls[0]["include_raw_content"] == "text"


@pytest.mark.asyncio
async def test_not_configured(monkeypatch):
    from app.skills.scout.discovery import DiscoveryIn, vendor_discovery
    monkeypatch.setattr(web, "_key", lambda: "")
    with pytest.raises(web.WebNotConfigured):
        await web.search("q")
    env = await vendor_discovery(None, DiscoveryIn(package_id="00000000-0000-0000-0000-000000000000"))
    assert env.result["configured"] is False and env.needs_human and env.confidence == 0


@needs_db
@pytest.mark.asyncio
async def test_store_pages_expiry(conn, monkeypatch):
    monkeypatch.setattr(web, "_key", lambda: "tvly-test")
    ids = await web.store_pages(conn, [{"url": "https://t.example/1", "title": "t", "content": "hello"}], query="q")
    row = await conn.fetchrow("SELECT expires_at, bytes FROM web_pages WHERE id=$1", ids[0])
    assert row["bytes"] == 5
    assert await conn.fetchval("SELECT $1::timestamptz > now()", row["expires_at"])
    await conn.execute("DELETE FROM web_pages WHERE id=$1", ids[0])


@needs_db
@pytest.mark.asyncio
async def test_vendor_discovery_end_to_end_drops_invented_url(conn, monkeypatch):
    from app.skills.scout.discovery import DiscoveryIn, vendor_discovery
    mock_tavily(monkeypatch)
    pid = await conn.fetchval("SELECT id FROM packages ORDER BY name LIMIT 1")
    assert pid, "run python -m seed.load first"
    llm_text = json.dumps([
        {"name": "Acme Panels", "website": "acme-panels.in", "city": "Jaipur", "why": "LT panels", "source_url": "https://www.acme-panels.in/lt"},
        {"name": "Acme Panels", "website": "dup", "city": "", "why": "dup", "source_url": "https://www.acme-panels.in/lt"},
        {"name": "Ghost Ltd", "website": "ghost.in", "city": "", "why": "invented", "source_url": "https://invented.example/x"},
    ])
    ctx = await fake_ctx(conn, llm_text)
    try:
        env = await vendor_discovery(ctx, DiscoveryIn(package_id=str(pid)))
        names = [c["name"] for c in env.result["candidates"]]
        assert names == ["Acme Panels"]                       # invented URL and duplicate dropped
        assert env.result["claims"][0]["sources"] == ["https://www.acme-panels.in/lt"]
        assert env.meta["label"] == "sourced" and env.needs_human is False
        assert env.result["pages_stored"] == 2
        assert await conn.fetchval("SELECT count(*) FROM vendor_candidates WHERE package_id=$1", pid) == 1
        # fallback path: LLM returns garbage
        ctx2 = await fake_ctx(conn, "sorry, no json")
        env2 = await vendor_discovery(ctx2, DiscoveryIn(package_id=str(pid)))
        assert len(env2.result["candidates"]) == 2 and env2.result["candidates"][0]["why"] == "listed in search result"
    finally:
        await conn.execute("DELETE FROM vendor_candidates WHERE package_id=$1", pid)
        await conn.execute("DELETE FROM web_pages WHERE url LIKE 'https://%acme-panels.in%' OR url LIKE 'https://bolt.example%'")


@needs_db
@pytest.mark.asyncio
async def test_track_record_no_public_record(conn, monkeypatch):
    from app.skills.auditor.track_record import TrackIn, track_record
    mock_tavily(monkeypatch)
    pid = await conn.fetchval("SELECT package_id FROM bids LIMIT 1")
    ctx = await fake_ctx(conn, "[]")      # LLM finds nothing relevant
    try:
        env = await track_record(ctx, TrackIn(package_id=str(pid)))
        assert env.needs_human is False
        assert all(v["public_search"] == "No public record found" for v in env.result["vendors"])
        assert "on_time_rate" in env.result["vendors"][0]["own_record"]
        flag = json.dumps([{"relevant": True, "red_flag": True, "summary": "Debarred in 2020", "source_url": "https://bolt.example/about"},
                           {"relevant": True, "red_flag": True, "summary": "invented", "source_url": "https://nope.example"}])
        env2 = await track_record(await fake_ctx(conn, flag), TrackIn(package_id=str(pid)))
        assert env2.needs_human and env2.result["claims"][0]["sources"] == ["https://bolt.example/about"]
    finally:
        await conn.execute("DELETE FROM web_pages WHERE url LIKE 'https://%acme-panels.in%' OR url LIKE 'https://bolt.example%'")


@needs_db
@pytest.mark.asyncio
async def test_alternatives_needs_human(conn, monkeypatch):
    from app.skills.tracker.alternatives import AlternativesIn, alternatives
    mock_tavily(monkeypatch)
    po = await conn.fetchval("SELECT id FROM purchase_orders LIMIT 1")
    txt = json.dumps([{"maker": "Bolt", "model": "B1", "key_specs": "630A", "source_url": "https://bolt.example/about"},
                      {"maker": "X", "model": "Y", "key_specs": "", "source_url": "https://invented.example"}])
    try:
        env = await alternatives(await fake_ctx(conn, txt), AlternativesIn(po_id=str(po)))
        assert env.needs_human and env.reason == "An engineer must confirm each option against the spec"
        assert [o["maker"] for o in env.result["options"]] == ["Bolt"]
        assert "compatible" not in json.dumps(env.result["claims"]).replace("never compatible", "")
    finally:
        await conn.execute("DELETE FROM web_pages WHERE url LIKE 'https://%acme-panels.in%' OR url LIKE 'https://bolt.example%'")
