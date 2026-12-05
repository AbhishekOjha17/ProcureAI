"""tracker.lead_time and the synthetic delivery history. Needs DATABASE_URL (wipes demo rows)."""
import json
import os
from datetime import date, timedelta
from pathlib import Path

import pytest
import pytest_asyncio

from app.skills.tracker import lead_time as lt
from seed.history import seed_history

pytestmark = pytest.mark.asyncio
needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="DATABASE_URL not set")

DDL = """CREATE TABLE IF NOT EXISTS delivery_history (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  vendor_id uuid NOT NULL REFERENCES vendors(id) ON DELETE CASCADE,
  item_kind text NOT NULL, promised_days int NOT NULL, actual_days int NOT NULL,
  delivered_on date NOT NULL, source text NOT NULL DEFAULT 'synthetic')"""


@pytest_asyncio.fixture
async def conn():
    import asyncpg
    from seed import load
    c = await asyncpg.connect(os.environ["DATABASE_URL"], statement_cache_size=0)
    await c.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")
    await c.execute(DDL)
    await c.close()
    await load.main()                      # wipes and reseeds the demo org
    c = await asyncpg.connect(os.environ["DATABASE_URL"], statement_cache_size=0)
    await c.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")
    await c.execute("TRUNCATE delivery_history")
    org = await c.fetchval("SELECT id FROM orgs LIMIT 1")
    await seed_history(c, org)
    yield c
    await c.close()


def make_ctx(conn):
    from app.harness.core import SYSTEM, SkillContext, Tracer
    return SkillContext(conn, SYSTEM, Tracer(conn))


async def forecast(conn, po_id=None):
    env = await lt.lead_time(make_ctx(conn), lt.LeadTimeIn(po_id=po_id))
    return env, {o["short"]: o for o in env.result["orders"]}


@needs_db
async def test_history_deterministic_and_vendor_d_bad_on_busduct(conn):
    async def snapshot():
        return [tuple(r) for r in await conn.fetch(
            "SELECT v.short, item_kind, promised_days, actual_days FROM delivery_history h JOIN vendors v ON v.id=h.vendor_id "
            "ORDER BY 1,2,3,4")]
    first = await snapshot()
    org = await conn.fetchval("SELECT id FROM orgs LIMIT 1")
    assert await seed_history(conn, org) == len(first)
    assert await snapshot() == first
    counts = {r["short"]: r["n"] for r in await conn.fetch(
        "SELECT v.short, count(*) n FROM delivery_history h JOIN vendors v ON v.id=h.vendor_id GROUP BY 1")}
    assert set(counts) == set("ABCD") and all(25 <= n <= 42 for n in counts.values())

    async def late_share(short, kind):
        r = await conn.fetchrow(
            "SELECT avg((actual_days > promised_days)::int)::float s FROM delivery_history h JOIN vendors v ON v.id=h.vendor_id "
            "WHERE v.short=$1 AND item_kind=$2", short, kind)
        return r["s"]
    assert await late_share("D", "busduct") > await late_share("A", "busduct") + 0.3
    assert await late_share("D", "accessory") == 0
    assert await conn.fetchval("SELECT count(*) FROM delivery_history WHERE source<>'synthetic'") == 0


@needs_db
async def test_skill_on_seeded_orders(conn):
    env, o = await forecast(conn)
    assert set(o) == {"A", "B", "D"}
    d = o["D"]
    assert d["p10"] <= d["p50"] <= d["p90"] and 0 < d["p_late"] <= 1
    assert d["p_late"] > 0.5 and d["history_level"] == "vendor+kind" and d["history_rows"] == 14
    assert "late 9 of 14" in d["history_note"]
    assert o["A"]["p_late"] < d["p_late"]
    assert env.needs_human and "will probably arrive late" in env.reason
    assert env.result["claims"] and env.meta["label"] == "simulated"
    # saved back for other skills
    st = await conn.fetchval("SELECT state FROM purchase_orders WHERE id=$1::uuid", d["po_id"])
    assert st["p_late"] == d["p_late"] and "lead_p50_slip" in st and st["escalated"] == 1
    assert await conn.fetchval("SELECT count(*) FROM ledger_events WHERE event_type='lead_time_forecast'") >= 1
    # stable between runs
    _, again = await forecast(conn, d["po_id"])
    assert again["D"]["p50"] == d["p50"] and again["D"]["p_late"] == d["p_late"]


@needs_db
async def test_market_fallback_for_vendor_without_history(conn):
    org = await conn.fetchval("SELECT id FROM orgs LIMIT 1")
    new_v = await conn.fetchval("INSERT INTO vendors (org_id, name, short) VALUES ($1,'Newco','N') RETURNING id", org)
    await conn.execute("UPDATE purchase_orders SET vendor_id=$1 WHERE item LIKE 'Rubber%'", new_v)
    _, o = await forecast(conn)
    assert o["N"]["history_level"] == "market" and o["N"]["history_rows"] > 6


@needs_db
async def test_vendor_level_fallback(conn):
    # panel history of B reduced below 6 rows -> falls back to all of B's rows
    await conn.execute("DELETE FROM delivery_history WHERE item_kind='panel' AND vendor_id=(SELECT id FROM vendors WHERE short='B') "
                       "AND id NOT IN (SELECT id FROM delivery_history WHERE item_kind='panel' AND vendor_id=(SELECT id FROM vendors WHERE short='B') LIMIT 3)")
    _, o = await forecast(conn)
    assert o["B"]["history_level"] == "vendor"


@needs_db
async def test_hedge_adjustment_adds_days(conn, monkeypatch):
    base_env, base = await forecast(conn)
    real = lt.po_state

    async def hedged(ctx, po_id):
        state, po = await real(ctx, po_id)
        return {**state, "last_reply_hedge": 0.9, "belief_slip": 0.0}, po

    async def calm(ctx, po_id):
        state, po = await real(ctx, po_id)
        return {**state, "last_reply_hedge": 0.1, "belief_slip": 0.0}, po
    monkeypatch.setattr(lt, "po_state", calm)
    _, c = await forecast(conn)
    monkeypatch.setattr(lt, "po_state", hedged)
    _, h = await forecast(conn)
    for k in "ABD":
        assert date.fromisoformat(h[k]["p50"]) - date.fromisoformat(c[k]["p50"]) == timedelta(days=2)
        assert h[k]["adjustments"] == [{"why": "last reply hedged (0.90)", "days": 2}] and c[k]["adjustments"] == []
    assert base["B"]["adjustments"]       # seeded B has a hedged reply and a belief_slip


@needs_db
async def test_coverage_is_honest(conn):
    _, o = await forecast(conn)
    for x in o.values():
        assert 0.6 <= x["coverage_p10_p90"] <= 0.95, x["coverage_p10_p90"]
        assert x["coverage_label"] == "simulated on synthetic history"


@needs_db
async def test_runs_through_harness(conn):
    from app.db import pool as dbpool
    from app.harness import core
    await dbpool.open_pool()
    try:
        env = await core.run("tracker.lead_time", {}, core.SYSTEM, conn=conn)
    except core.Forbidden:
        pytest.skip("system principal has no role access in this DB")
    assert env.result["orders"]
