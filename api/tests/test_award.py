"""Award card and the award -> purchase order -> Tracker chain. The pure decision needs no database."""
import os
from datetime import date

import pytest
import pytest_asyncio

from app.skills.auditor.award import decide

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="DATABASE_URL not set")
TODAY = date(2026, 12, 5)

LEV = {"vendors": {"A": "Shakti", "B": "Bharat", "C": "Chambal", "E": "Shree"},
       "totals": {"A": {"quoted": 172_37_450, "adjusted_range": [172_37_450, 172_37_450]},
                  "B": {"quoted": 168_45_000, "adjusted_range": [171_90_000, 172_70_000], "excluded_items": 1},
                  "C": {"quoted": 173_74_000, "adjusted_range": [173_74_000, 173_74_000]},
                  "E": {"quoted": 172_50_000, "adjusted_range": [172_50_000, 172_50_000]}}}
CART = {"flagged": ["AC"]}
COMP = {"clauses": [{"id": "3.6", "text": "Delivery within 10 weeks of order"}],
        "matrix": {"3.6": {"A": {"status": "complies", "quote": "delivery in 8 weeks"}, "B": {"status": "complies", "quote": "9 weeks"},
                           "C": {"status": "complies"}, "E": {"status": "complies", "quote": "dispatch within 6 weeks"}}},
        "summary": {}, "issues": [{"clause": "3.5", "vendor": "B", "status": "does_not_comply", "evidence": "12 months"}]}
OQ = {"question": {"to": "Bharat", "about": "B:LB-13", "text": "Is testing included?"},
      "questions_ranked": [{"unknown": "B:LB-13", "range_inr": [3_45_000, 4_25_000]}], "reply": None, "known": {}}


def test_collusion_and_spec_fail_are_out_and_cheapest_clean_bid_wins():
    r = decide(LEV, CART, COMP, None, OQ, date(2026, 12, 20), TODAY)
    rows = {x["short"]: x for x in r["rows"]}
    assert not rows["A"]["eligible"] and "collusion" in rows["A"]["why_out"][0]
    assert not rows["B"]["eligible"] and "fails spec 3.5" in rows["B"]["why_out"]
    assert r["status"] == "recommend" and r["pick"] == "E"
    assert rows["E"]["delivery"]["promised"] == "2027-01-16" and rows["E"]["delivery"]["late_days"] == 27
    assert "No answer changes the pick" in r["question"]["flip"]          # B is out anyway
    assert rows["A"]["record"]["checked"] is False


def test_open_question_that_can_flip_the_pick_holds_the_award():
    comp = {**COMP, "issues": []}                                          # B now passes the spec
    lev = {**LEV, "totals": {k: v for k, v in LEV["totals"].items() if k in "BE"}}
    r = decide(lev, {"flagged": []}, comp, None, OQ, None, TODAY)
    assert r["pick"] == "B" and r["status"] == "hold" and r["question"]["changes_pick"]
    assert "above ₹" in r["question"]["flip"]


def test_nothing_passes_means_do_not_award():
    r = decide({"vendors": {"A": "x"}, "totals": {"A": LEV["totals"]["A"]}}, {"flagged": ["AC"]}, COMP, None, None, None, TODAY)
    assert r["status"] == "do_not_award" and r["pick"] is None


@pytest_asyncio.fixture
async def conn():
    from app.db import pool as poolmod
    poolmod._pool = None
    await poolmod.open_pool()
    from app.models import runtime
    runtime.load()
    import app.skills.load_all  # noqa: F401  registers skills
    from app.skills.load_all import sync_registry
    from seed import load
    await load.main()
    from app.agents.scheduler import ensure_schedules
    async with poolmod.pool().acquire() as c:
        await sync_registry(c)
        await ensure_schedules(c)
        yield c
    await poolmod.pool().close()
    poolmod._pool = None


@needs_db
@pytest.mark.asyncio
async def test_approved_award_creates_an_order_tracker_watches(conn):
    """check_bids ends with the award card; proposing an award makes an approval; approving it creates an open order
    and wakes Tracker, whose next watch includes the new order."""
    from app.harness.core import Principal
    from app.jobs import runner
    from app.jobs.approvals import decide_approval
    buyer = await conn.fetchrow("SELECT u.id, u.role_id, u.name FROM users u WHERE u.email LIKE 'buyer%'")
    me = Principal("user", str(buyer["id"]), str(buyer["role_id"]), buyer["name"])
    pkg = str(await conn.fetchval("SELECT id FROM packages ORDER BY name LIMIT 1"))
    await runner.create_job(conn, template="check_bids", args={"package_id": pkg}, principal=me)
    for _ in range(20):
        if not await runner.run_one(conn):
            break
    card = await conn.fetchval("SELECT output FROM job_steps WHERE skill_id='auditor.award' AND status='done'")
    assert card and card["result"]["rows"] and card["result"]["status"] in ("recommend", "hold", "do_not_award")
    before = await conn.fetchval("SELECT count(*) FROM purchase_orders")
    await runner.create_job(conn, template="single", principal=me,
                            args={"skill": "auditor.award", "input": {"package_id": pkg, "propose": True, "vendor": "A", "reason": "test"}})
    for _ in range(5):
        if not await runner.run_one(conn):
            break
    aid = await conn.fetchval("SELECT id FROM approvals WHERE action='award' AND status='pending'")
    assert aid
    res = await decide_approval(conn, aid, me, "approve")
    assert res["po_id"]
    po = await conn.fetchrow("SELECT status, state, vendor_id FROM purchase_orders WHERE id=$1::uuid", res["po_id"])
    assert po["status"] == "open" and po["state"]["award_approval"] == str(aid)
    assert await conn.fetchval("SELECT count(*) FROM purchase_orders") == before + 1
    assert await conn.fetchval("SELECT stage FROM packages WHERE id=$1::uuid", pkg) == "awarded"
    again = await decide_approval(conn, aid, me, "approve")                # deciding twice does not make a second order
    assert again.get("note") == "already decided" and await conn.fetchval("SELECT count(*) FROM purchase_orders") == before + 1
    due = await conn.fetchval("SELECT next_run_at <= now() FROM agent_schedules WHERE agent='tracker' AND task='watch_orders'")
    assert due
