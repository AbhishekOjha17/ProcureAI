"""Follow-up priority from the schedule DAG. The pure ranking needs no database; the skill test needs DATABASE_URL."""
import os
from datetime import date

import pytest

from app.skills.tracker.priority import rank, score_order, tier_of

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="DATABASE_URL not set")
TODAY = date(2026, 12, 5)


def test_long_lead_critical_item_is_chased_harder_than_quick_item():
    acts = [{"code": "A1", "name": "Design", "duration_days": 5, "depends_on": [], "po_id": None},
            {"code": "A2", "name": "Item A delivery", "duration_days": 10, "depends_on": ["A1"], "po_id": "pa"},
            {"code": "A3", "name": "Item B delivery", "duration_days": 2, "depends_on": ["A1"], "po_id": "pb"},
            {"code": "A4", "name": "Install", "duration_days": 4, "depends_on": ["A2", "A3"], "po_id": None},
            {"code": "A5", "name": "Commission", "duration_days": 2, "depends_on": ["A4"], "po_id": None}]
    orders = [{"id": "pa", "item": "Item A", "lead_days": 10, "need_by": date(2026, 12, 15), "promised_date": date(2026, 12, 15),
               "p_late": 0.4, "last_chased": None},
              {"id": "pb", "item": "Item B", "lead_days": 2, "need_by": date(2026, 12, 15), "promised_date": date(2026, 12, 14),
               "p_late": 0.1, "last_chased": None}]
    r = rank(orders, acts, TODAY)
    a, b = r["orders"]
    assert a["item"] == "Item A" and a["on_critical_path"] and a["downstream"] == 2
    assert a["tier"] == "aggressive" and a["every_days"] == 2 and a["tone"] == "firm"
    assert a["active"] and a["next_chase"] == TODAY.isoformat()        # window opened: 10-day lead, needed in 10 days
    assert b["tier"] == "relaxed" and b["every_days"] == 7 and not b["active"]   # 8 days of slack, ships in 2 days, not late
    assert "10-day lead time" in a["why"] and "critical path" in a["why"]
    crit = {(e["from"], e["to"]) for e in r["graph"]["edges"] if e["critical"]}
    assert ("A1", "A2") in crit and ("A1", "A3") not in crit


def test_score_parts_and_tiers():
    s = score_order(90, 0, 1.0, 4)
    assert s["score"] == 100 and s["parts"]["critical"] == 30
    assert tier_of(59.9)[0] == "steady" and tier_of(34.9)[0] == "relaxed" and tier_of(60)[0] == "aggressive"
    assert score_order(5, None, 0, 0)["parts"]["critical"] == 0          # not on the schedule: no critical points


@needs_db
async def test_skill_on_seed_data_ranks_busduct_first():
    from app.db import pool as poolmod
    poolmod._pool = None
    await poolmod.open_pool()
    try:
        import app.skills.load_all  # noqa: F401
        from seed import load
        await load.main()
        from app.harness.core import SYSTEM, run
        from app.skills.load_all import sync_registry
        async with poolmod.pool().acquire() as c:
            await sync_registry(c)
            env = await run("tracker.followup_priority", {}, SYSTEM, conn=c)
            orders = env.result["orders"]
            assert orders[0]["item"].lower().startswith("busduct") and orders[0]["tier"] == "aggressive"
            st = await c.fetchval("SELECT state FROM purchase_orders WHERE id=$1::uuid", orders[0]["po_id"])
            assert st["tier"] == "aggressive" and st["chase_every_days"] == 2
            assert env.result["graph"]["nodes"] and env.result["graph"]["edges"]
    finally:
        await poolmod.pool().close()
        poolmod._pool = None
