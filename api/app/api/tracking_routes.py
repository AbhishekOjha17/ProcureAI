"""Delivery tracking routes. /tracking/* need a login; /t/{code}* are public for the driver (the code is the secret)."""
from __future__ import annotations

import time
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.auth.deps import current_principal
from app.db.pool import pool
from app.harness import core
from app.integrations import tracking

router = APIRouter(prefix="/api/v1")
_last_ping: dict[str, float] = {}
MIN_GAP_S = 5          # light rate limit per code


@router.post("/tracking/{po_id}/link")
async def tracking_link(po_id: uuid.UUID, p: core.Principal = Depends(current_principal)):
    if p.kind == "user" and not p.role_id:
        raise HTTPException(403, "your role cannot do this")
    async with pool().acquire() as c:
        try:
            return await tracking.ensure_link(c, po_id)
        except LookupError:
            raise HTTPException(404, "no such order")


@router.get("/tracking")
async def tracking_overview(p: core.Principal = Depends(current_principal)):
    async with pool().acquire() as c:
        pos = await c.fetch("""SELECT o.id, o.item, o.need_by, o.promised_date, v.name vendor,
                                      l.code, l.chat_id IS NOT NULL driver_on_telegram, l.last_seen_at
                               FROM purchase_orders o JOIN vendors v ON v.id=o.vendor_id
                               LEFT JOIN LATERAL (SELECT * FROM tracking_links t WHERE t.po_id=o.id ORDER BY created_at DESC LIMIT 1) l ON true
                               WHERE o.status='open' ORDER BY o.need_by""")
        out = []
        for o in pos:
            pings = await c.fetch("SELECT lat, lon, source, at FROM location_pings WHERE po_id=$1 ORDER BY at DESC LIMIT 50", o["id"])
            row = {"po_id": str(o["id"]), "item": o["item"], "vendor": o["vendor"], "need_by": str(o["need_by"]),
                   "promised": str(o["promised_date"]), "link": bool(o["code"]), "driver_on_telegram": o["driver_on_telegram"] or False,
                   "trail": [[x["lat"], x["lon"]] for x in reversed(pings)], "latest": None, "distance": None, "weather": None}
            if pings:
                last = pings[0]
                row["latest"] = {"lat": last["lat"], "lon": last["lon"], "source": last["source"], "at": last["at"].isoformat()}
                row["distance"] = tracking.distance_to_site(last["lat"], last["lon"])
                row["weather"] = await tracking.weather_risk(last["lat"], last["lon"])
            out.append(row)
    return {"site": tracking.site(), "orders": out, "assumed_kmh": tracking.ASSUMED_KMH}


class PingIn(BaseModel):
    lat: float
    lon: float
    accuracy: float | None = None


@router.get("/t/{code}")
async def driver_page(code: str):
    async with pool().acquire() as c:
        r = await c.fetchrow("SELECT o.item FROM tracking_links l JOIN purchase_orders o ON o.id=l.po_id WHERE l.code=$1", code)
    if r is None:
        raise HTTPException(404, "this link is not valid")
    return {"item": r["item"], "site": tracking.site()["name"]}


@router.post("/t/{code}/ping")
async def driver_ping(code: str, body: PingIn):
    if not tracking.valid(body.lat, body.lon):
        raise HTTPException(422, "latitude or longitude out of range")
    now = time.time()
    if now - _last_ping.get(code, 0) < MIN_GAP_S:
        return {"ok": True, "note": "too soon, skipped"}
    async with pool().acquire() as c:
        l = await c.fetchrow("SELECT id, po_id FROM tracking_links WHERE code=$1", code)
        if l is None:
            raise HTTPException(404, "this link is not valid")
        _last_ping[code] = now
        await tracking.add_ping(c, l["id"], l["po_id"], body.lat, body.lon, "web",
                                round(body.accuracy, 1) if body.accuracy is not None else None)
    return {"ok": True, **tracking.distance_to_site(body.lat, body.lon)}
