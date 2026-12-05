"""Agents wake on their own: they start work only when there is something to do, and never twice for the same thing."""
import os

import pytest
import pytest_asyncio

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="DATABASE_URL not set")


@pytest_asyncio.fixture
async def conn():
    from app.db import pool as poolmod
    poolmod._pool = None
    await poolmod.open_pool()
    from app.models import runtime
    runtime.load()
    import app.skills.load_all  # noqa: F401  registers skills
    from seed import load
    await load.main()                                  # fresh demo org
    from app.agents.scheduler import ensure_schedules
    async with poolmod.pool().acquire() as c:
        await ensure_schedules(c)
        yield c
    await poolmod.pool().close()
    poolmod._pool = None


async def _jobs(c, by: str) -> int:
    return await c.fetchval("SELECT count(*) FROM jobs WHERE principal->>'id'=$1", by)


@needs_db
@pytest.mark.asyncio
async def test_auditor_audits_new_bids_once(conn):
    from app.agents.scheduler import run_task
    s1 = await run_task(conn, "auditor", "bid_sweep", "schedule")
    assert "audited" in s1 and await _jobs(conn, "agent:auditor") == 2          # check_bids + spec check
    s2 = await run_task(conn, "auditor", "bid_sweep", "schedule")
    assert "up to date" in s2 and await _jobs(conn, "agent:auditor") == 2       # nothing new: no new jobs
    w = await conn.fetch("SELECT reason, status FROM agent_wakeups WHERE agent='auditor' ORDER BY at")
    assert [r["reason"] for r in w] == ["schedule", "schedule"]


@needs_db
@pytest.mark.asyncio
async def test_tracker_drafts_followup_only_once(conn):
    from app.agents.scheduler import run_task
    s1 = await run_task(conn, "tracker", "watch_orders", "schedule")
    assert "Checked 3 order(s)" in s1 and "drafted follow-up for Busduct" in s1
    steps = await conn.fetch("""SELECT s.skill_id FROM job_steps s JOIN jobs j ON j.id=s.job_id
                                WHERE j.principal->>'id'='agent:tracker' ORDER BY s.skill_id""")
    skills = {r["skill_id"] for r in steps}
    assert {"tracker.lead_time", "tracker.critical_items", "tracker.next_action", "tracker.followups"} <= skills
    # pretend the follow-up is already waiting for approval: the next wake-up must not draft another
    po = await conn.fetchval("SELECT id FROM purchase_orders WHERE item LIKE 'Busduct%'")
    await conn.execute("""INSERT INTO approvals (action, payload) VALUES ('send_followup', jsonb_build_object('po_id', $1::text))""", str(po))
    s2 = await run_task(conn, "tracker", "watch_orders", "schedule")
    assert "drafted" not in s2


@needs_db
@pytest.mark.asyncio
async def test_event_trigger_wakes_task_now(conn):
    from app.agents.scheduler import trigger
    await conn.execute("UPDATE agent_schedules SET next_run_at=now() + interval '1 hour' WHERE agent='auditor'")
    await trigger(conn, "auditor", "bid_sweep", "new bid from Shree")
    r = await conn.fetchrow("SELECT next_run_at <= now() due, last_status FROM agent_schedules WHERE agent='auditor' AND task='bid_sweep'")
    assert r["due"] and r["last_status"] == "triggered: new bid from Shree"


@needs_db
@pytest.mark.asyncio
async def test_agent_jobs_respect_approval(conn):
    """An agent can draft, never send: the follow-up becomes a pending approval, the outbox stays empty."""
    from app.agents.scheduler import run_task
    from app.jobs import runner
    await run_task(conn, "tracker", "watch_orders", "schedule")
    for _ in range(40):                                # run every step the agent queued
        if not await runner.run_one(conn):
            break
    assert await conn.fetchval("SELECT count(*) FROM job_steps WHERE status='done'") >= 5
    assert await conn.fetchval("SELECT count(*) FROM approvals WHERE status='pending' AND action='send_followup'") == 1
    assert await conn.fetchval("SELECT count(*) FROM outbox") == 0              # nothing sent without a person
