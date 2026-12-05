"""Delivery tracking: drivers share their location (Telegram or a web link), we show how far they are from site.

Distances are straight-line (haversine). ETA uses an ASSUMED average road speed, labelled as such.
Weather comes from Open-Meteo (free, no key). The delay rule is a simple labelled rule, not a model.
"""
from __future__ import annotations

import html
import logging
import math
import secrets
import time
import uuid

import httpx

from app.config import settings

log = logging.getLogger("tracking")
ASSUMED_KMH = 45.0
CODE_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"
OPEN_METEO = "https://api.open-meteo.com/v1/forecast"
_cache: dict[tuple, tuple[float, dict]] = {}
CACHE_S = 15 * 60
THUNDER = {95, 96, 99}
HEAVY = {65, 67, 75, 82, 86}          # heavy rain / snow / violent showers


def site() -> dict:
    s = settings()
    return {"name": getattr(s, "site_name", "Mumbai site"), "lat": float(getattr(s, "site_lat", 19.0760)),
            "lon": float(getattr(s, "site_lon", 72.8777))}


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def distance_to_site(lat: float, lon: float) -> dict:
    st = site()
    km = haversine_km(lat, lon, st["lat"], st["lon"])
    # road distance is longer than a straight line; 1.3 is a common rule of thumb (labelled)
    road = km * 1.3
    return {"km": round(km, 1), "road_km_est": round(road, 1), "eta_hours": round(road / ASSUMED_KMH, 1),
            "assumed_kmh": ASSUMED_KMH, "label": "assumed"}


def valid(lat, lon) -> bool:
    try:
        return -90 <= float(lat) <= 90 and -180 <= float(lon) <= 180
    except (TypeError, ValueError):
        return False


def rule(current: dict, hourly: dict) -> dict:
    """Labelled rule on Open-Meteo data. high: thunderstorm, heavy rain >10 mm/h or gusts >60 km/h in the next 24 h."""
    reasons, level = [], "low"
    precip = [x for x in (hourly.get("precipitation") or [])[:24] if x is not None]
    gusts = [x for x in (hourly.get("wind_gusts_10m") or [])[:24] if x is not None]
    codes = [x for x in (hourly.get("weather_code") or [])[:24] if x is not None]
    if current.get("weather_code") is not None:
        codes.append(current["weather_code"])
    if current.get("precipitation") is not None:
        precip.append(current["precipitation"])
    if current.get("wind_gusts_10m") is not None:
        gusts.append(current["wind_gusts_10m"])
    mp, mg = max(precip, default=0), max(gusts, default=0)
    if set(codes) & THUNDER:
        reasons.append("thunderstorm forecast")
        level = "high"
    if mp > 10:
        reasons.append(f"heavy rain up to {mp:.0f} mm/h")
        level = "high"
    elif mp > 2.5 or set(codes) & HEAVY:
        reasons.append(f"rain up to {mp:.1f} mm/h")
        level = "medium" if level == "low" else level
    if mg > 60:
        reasons.append(f"gusts up to {mg:.0f} km/h")
        level = "high"
    elif mg > 40:
        reasons.append(f"gusts up to {mg:.0f} km/h")
        level = "medium" if level == "low" else level
    if not reasons:
        reasons.append("no rain or strong wind in the next 24 h")
    return {"level": level, "reasons": reasons, "source": "Open-Meteo", "rule": "labelled rule, not a model"}


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=6)


async def weather_risk(lat: float, lon: float) -> dict:
    """Never raises. Cached per ~1 km cell for 15 minutes."""
    key = (round(lat, 2), round(lon, 2))
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < CACHE_S:
        return hit[1]
    try:
        async with _client() as c:
            r = await c.get(OPEN_METEO, params={
                "latitude": lat, "longitude": lon, "forecast_days": 2, "timezone": "auto",
                "current": "precipitation,wind_gusts_10m,weather_code",
                "hourly": "precipitation,wind_gusts_10m,weather_code"})
            r.raise_for_status()
            data = r.json()
        out = rule(data.get("current") or {}, data.get("hourly") or {})
    except Exception as e:  # noqa: BLE001
        log.warning("open-meteo failed: %s", type(e).__name__)
        return {"level": "unknown", "reasons": ["weather service not reachable"], "source": "Open-Meteo"}
    _cache[key] = (time.time(), out)
    return out


def _code() -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(10))


async def ensure_link(conn, po_id) -> dict:
    """One share link per open order (re-used). Returns the codes and the message to forward to the driver."""
    po = await conn.fetchrow("SELECT o.id, o.item, v.name vendor FROM purchase_orders o JOIN vendors v ON v.id=o.vendor_id WHERE o.id=$1",
                             uuid.UUID(str(po_id)))
    if po is None:
        raise LookupError("no such order")
    row = await conn.fetchrow("SELECT id, code, chat_id FROM tracking_links WHERE po_id=$1 ORDER BY created_at DESC LIMIT 1", po["id"])
    if row is None:
        row = await conn.fetchrow("INSERT INTO tracking_links (po_id, code) VALUES ($1,$2) RETURNING id, code, chat_id", po["id"], _code())
    from app.integrations import telegram as tg
    bot = await tg.bot_username() if tg.configured() else None
    web = f"{(getattr(settings(), 'web_base_url', '') or 'http://localhost:3000').rstrip('/')}/t/{row['code']}"
    tg_link = f"https://t.me/{bot}?start=trk_{row['code']}" if bot else None
    st = site()
    msg = (f"Hello, this is the {st['name']} team. Please share your live location for the {po['item']} delivery "
           f"so we can plan unloading. " + (f"On Telegram: open {tg_link} and tap 'Share my location'. " if tg_link else "")
           + f"Or open {web} in your phone browser and tap 'Share my location'. Thank you!")
    return {"po_id": str(po["id"]), "item": po["item"], "vendor": po["vendor"], "code": row["code"], "telegram_link": tg_link,
            "web_link": web, "message": msg, "driver_linked": row["chat_id"] is not None}


async def add_ping(conn, link_id, po_id, lat: float, lon: float, source: str, accuracy=None) -> bool:
    """Store a ping. Returns True if it is the first ping for this link (so the team gets told)."""
    first = not await conn.fetchval("SELECT 1 FROM location_pings WHERE link_id=$1 LIMIT 1", link_id)
    await conn.execute("INSERT INTO location_pings (po_id, link_id, lat, lon, accuracy_m, source) VALUES ($1,$2,$3,$4,$5,$6)",
                       po_id, link_id, float(lat), float(lon), accuracy, source)
    await conn.execute("UPDATE tracking_links SET last_seen_at=now() WHERE id=$1", link_id)
    if first:
        try:
            await announce(conn, po_id, float(lat), float(lon))
        except Exception as e:  # noqa: BLE001
            log.warning("tracking announce failed: %s", type(e).__name__)
    return first


async def announce(conn, po_id, lat: float, lon: float) -> None:
    item = await conn.fetchval("SELECT item FROM purchase_orders WHERE id=$1", po_id)
    d, w = distance_to_site(lat, lon), await weather_risk(lat, lon)
    st = site()
    text = (f"📍 Driver for <b>{html.escape(item or 'an order')}</b> shared location: {d['km']:.0f} km from {html.escape(st['name'])} "
            f"(straight line), ETA ~{d['eta_hours']:.1f} h (assumed {ASSUMED_KMH:.0f} km/h).\n"
            f"Weather there: {w['level']} ({html.escape('; '.join(w['reasons']))}).")
    from app.agents.scheduler import say
    await say(conn, "tracker", text)
