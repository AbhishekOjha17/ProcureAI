"""Delivery tracking: distance, weather rule, driver link, public ping, Telegram driver flow. HTTP is mocked."""
import json
import os
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio

from app.integrations import telegram as tg
from app.integrations import tracking

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="DATABASE_URL not set")
DRIVER = 900000777


def test_haversine_mumbai_pune():
    km = tracking.haversine_km(19.0760, 72.8777, 18.5204, 73.8567)
    assert 115 < km < 125                               # ~120 km straight line
    d = tracking.distance_to_site(18.5204, 73.8567)
    assert d["label"] == "assumed" and d["eta_hours"] == round(d["road_km_est"] / 45, 1)


def test_weather_rule_levels():
    calm = tracking.rule({"precipitation": 0, "wind_gusts_10m": 12, "weather_code": 1}, {"precipitation": [0] * 24, "wind_gusts_10m": [15] * 24})
    assert calm["level"] == "low"
    rain = tracking.rule({}, {"precipitation": [0, 4.0], "wind_gusts_10m": [20]})
    assert rain["level"] == "medium"
    storm = tracking.rule({"weather_code": 95}, {"precipitation": [12.0], "wind_gusts_10m": [70]})
    assert storm["level"] == "high" and len(storm["reasons"]) == 3


@pytest.mark.asyncio
async def test_weather_failure_is_unknown(monkeypatch):
    tracking._cache.clear()
    monkeypatch.setattr(tracking, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(500))))
    assert (await tracking.weather_risk(10.0, 10.0))["level"] == "unknown"


@pytest.mark.asyncio
async def test_weather_from_open_meteo(monkeypatch):
    tracking._cache.clear()
    body = {"current": {"precipitation": 0.2, "wind_gusts_10m": 65, "weather_code": 3}, "hourly": {"precipitation": [0.1], "wind_gusts_10m": [30]}}
    monkeypatch.setattr(tracking, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=body))))
    w = await tracking.weather_risk(19.0, 73.0)
    assert w["level"] == "high" and w["source"] == "Open-Meteo"


@pytest.fixture
def sent(monkeypatch):
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        method = req.url.path.rsplit("/", 1)[-1]
        calls.append((method, json.loads(req.content or b"{}")))
        res = {"username": "cc_bot"} if method == "getMe" else {"message_id": len(calls)} if method == "sendMessage" else True
        return httpx.Response(200, json={"ok": True, "result": res})
    monkeypatch.setattr(tg, "settings", lambda: SimpleNamespace(telegram_bot_token="1:X"))
    monkeypatch.setattr(tg, "_client", lambda timeout=30: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    tg._username["value"] = None
    monkeypatch.setattr(tracking, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json={"current": {}, "hourly": {"precipitation": [0], "wind_gusts_10m": [10]}}))))
    tracking._cache.clear()
    return calls


@pytest_asyncio.fixture
async def conn():
    from app.db import pool as dbpool
    from app.db.pool import close_pool, open_pool
    dbpool._pool = None
    pl = await open_pool()
    async with pl.acquire() as c:
        yield c
        await c.execute("DELETE FROM location_pings")
        await c.execute("DELETE FROM tracking_links")
    await close_pool()


@needs_db
@pytest.mark.asyncio
async def test_driver_link_telegram_and_web_ping(conn, sent):
    from app.agents import telegram_bot
    from app.api import tracking_routes
    po = await conn.fetchval("SELECT id FROM purchase_orders WHERE item ILIKE 'busduct%' LIMIT 1")
    link = await tracking.ensure_link(conn, po)
    assert link["telegram_link"] == f"https://t.me/cc_bot?start=trk_{link['code']}" and link["web_link"].endswith("/t/" + link["code"])
    assert (await tracking.ensure_link(conn, po))["code"] == link["code"]          # one link per order, reused

    # the driver opens the Telegram link: no account needed, gets a share-location button
    await telegram_bot.handle_update(conn, {"update_id": 1, "message": {"chat": {"id": DRIVER}, "text": f"/start trk_{link['code']}",
                                                                         "from": {"first_name": "Ravi"}}})
    kb = [p for m, p in sent if m == "sendMessage" and p.get("reply_markup", {}).get("keyboard")]
    assert kb and kb[0]["reply_markup"]["keyboard"][0][0]["request_location"] is True
    assert await conn.fetchval("SELECT driver_name FROM tracking_links WHERE code=$1", link["code"]) == "Ravi"

    # location, then a live-location update (edited_message)
    await telegram_bot.handle_update(conn, {"update_id": 2, "message": {"chat": {"id": DRIVER}, "location": {"latitude": 18.52, "longitude": 73.86}}})
    await telegram_bot.handle_update(conn, {"update_id": 3, "edited_message": {"chat": {"id": DRIVER}, "location": {"latitude": 18.60, "longitude": 73.70, "live_period": 900}}})
    rows = await conn.fetch("SELECT source FROM location_pings WHERE po_id=$1 ORDER BY at", po)
    assert [r["source"] for r in rows] == ["telegram", "telegram_live"]
    assert any("km from site" in p.get("text", "") for m, p in sent if m == "sendMessage")

    # public web ping: bad coordinates refused, good one stored
    with pytest.raises(Exception):
        await tracking_routes.driver_ping(link["code"], tracking_routes.PingIn(lat=120, lon=10))
    tracking_routes._last_ping.clear()
    res = await tracking_routes.driver_ping(link["code"], tracking_routes.PingIn(lat=19.2, lon=73.0))
    assert res["ok"] and res["km"] < 30
    page = await tracking_routes.driver_page(link["code"])
    assert page["item"].lower().startswith("busduct") and "amount" not in page

    # overview for the map
    ov = await tracking_routes.tracking_overview(SimpleNamespace(kind="user", role_id="x"))
    o = next(x for x in ov["orders"] if x["po_id"] == str(po))
    assert o["latest"]["source"] == "web" and o["distance"]["km"] < 30 and o["weather"]["level"] == "low" and len(o["trail"]) == 3
    assert ov["site"]["name"]


@needs_db
@pytest.mark.asyncio
async def test_unknown_chat_location_is_ignored_politely(conn, sent):
    from app.agents import telegram_bot
    await telegram_bot.handle_update(conn, {"update_id": 9, "message": {"chat": {"id": DRIVER + 1}, "location": {"latitude": 18.5, "longitude": 73.8}}})
    assert await conn.fetchval("SELECT count(*) FROM location_pings") == 0
    assert any("which delivery" in p.get("text", "") for m, p in sent if m == "sendMessage")
