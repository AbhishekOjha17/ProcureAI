"""Dashboard (queries now run together), MCP info, API keys and the ?key= fallback for MCP clients. Needs DATABASE_URL with seed data."""
import os

import pytest

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="DATABASE_URL not set")


@pytest.fixture
async def client():
    import httpx
    from app.config import settings
    from app.db.pool import close_pool, open_pool
    from app.main import app
    await open_pool()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            pw = os.environ.get("DEMO_PASSWORD", "countercheck-demo")
            admin = (await c.post("/api/v1/auth/login", json={"email": "admin@countercheck.demo", "password": pw})).json()["access_token"]
            buyer = (await c.post("/api/v1/auth/login", json={"email": "buyer@countercheck.demo", "password": pw})).json()["access_token"]
            yield c, {"authorization": f"Bearer {admin}"}, {"authorization": f"Bearer {buyer}"}
    finally:
        await close_pool()


@needs_db
async def test_dashboard_shape(client):
    c, _, buyer = client
    d = (await c.get("/api/v1/dashboard", headers=buyer)).json()
    assert set(d) >= {"kpis", "cost", "activity", "board", "funnel", "feed"}
    assert set(d["board"]) == {"working", "needs_you", "done"}
    assert [s["stage"] for s in d["funnel"]["stages"]] == ["Bids", "Lines read", "Flags", "Asked", "Answered"]


@needs_db
async def test_mcp_info_and_keys(client):
    c, admin, buyer = client
    info = (await c.get("/api/v1/mcp/info", headers=buyer)).json()
    assert {s["agent"] for s in info["servers"]} >= {"auditor", "tracker", "conductor"}
    assert info["is_admin"] is False
    assert any(t["name"] == "run_job" for s in info["servers"] if s["agent"] == "conductor" for t in s["tools"])
    assert (await c.post("/api/v1/api-keys", json={"name": "x"}, headers=buyer)).status_code == 403
    made = (await c.post("/api/v1/api-keys", json={"name": "test key"}, headers=admin)).json()
    assert made["key"].startswith("cc_live_")
    listed = (await c.get("/api/v1/api-keys", headers=admin)).json()
    assert any(k["id"] == made["id"] and not k["revoked"] for k in listed)
    assert (await c.post(f"/api/v1/api-keys/{made['id']}/revoke", headers=admin)).json()["revoked"] is True


def test_key_from_query_adds_header():
    import asyncio
    from app.main import _key_from_query
    seen = {}

    async def sub(scope, receive, send):
        seen["headers"] = dict(scope["headers"])
    wrapped = _key_from_query(sub)
    asyncio.run(wrapped({"type": "http", "headers": [], "query_string": b"key=cc_live_abc"}, None, None))
    assert seen["headers"][b"x-api-key"] == b"cc_live_abc"
    asyncio.run(wrapped({"type": "http", "headers": [(b"x-api-key", b"real")], "query_string": b"key=other"}, None, None))
    assert seen["headers"][b"x-api-key"] == b"real"
