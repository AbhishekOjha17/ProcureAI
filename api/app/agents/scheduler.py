"""Agents that wake up on their own.

Each agent has tasks on a timer (agent_schedules). The scheduler loop wakes due tasks, the task looks at the
pending work in the database and starts jobs only when there is something to do. Events (a new bid, a vendor
reply) wake a task early. Every wake-up is written to agent_wakeups, so the dashboard and Telegram can show
"Tracker woke at 08:00, checked 3 orders, drafted 1 follow-up".

Agents act as their own principal (kind=system, id=agent:<name>); anything that leaves the building still
waits for a person's approval, exactly as for a human-started job.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import timedelta

from app.harness import core
from app.jobs import bus, clock, runner

log = logging.getLogger("countercheck.agents")

# agent, task, title, every_minutes
DEFAULTS = [
    ("tracker", "watch_orders", "Check every open order, forecast arrival, chase late ones", 120),
    ("auditor", "bid_sweep", "Audit any package with new or changed bids", 30),
    ("herald", "push", "Send waiting approvals and finished work to people", 1),
    ("herald", "digest", "Morning summary to everyone linked", 1440),
    ("scout", "vendor_sweep", "Look for new vendors for open packages", 10080),
]


def agent_principal(agent: str) -> core.Principal:
    return core.Principal("system", f"agent:{agent}", None, agent.capitalize())


async def ensure_schedules(conn) -> None:
    from app.integrations import web
    for agent, task, title, every in DEFAULTS:
        enabled = web.configured() if (agent, task) == ("scout", "vendor_sweep") else True
        await conn.execute(
            """INSERT INTO agent_schedules (agent, task, title, every_minutes, enabled) VALUES ($1,$2,$3,$4,$5)
               ON CONFLICT (agent, task) DO UPDATE SET title=EXCLUDED.title""", agent, task, title, every, enabled)


async def record(conn, agent: str, task: str, reason: str, trigger: str | None, summary: str,
                 job_ids: list | None = None, status: str = "ok") -> None:
    await conn.execute(
        "INSERT INTO agent_wakeups (agent, task, reason, trigger, job_ids, summary, status) VALUES ($1,$2,$3,$4,$5,$6,$7)",
        agent, task, reason, trigger, [uuid.UUID(str(j)) for j in (job_ids or [])], summary, status)
    await bus.publish(None, {"type": "agent_wakeup", "agent": agent, "task": task, "summary": summary})


async def trigger(conn, agent: str, task: str, why: str) -> None:
    """An event wants this task now (e.g. a bid was uploaded). The loop picks it up within a few seconds."""
    await conn.execute("UPDATE agent_schedules SET next_run_at=now(), last_status='triggered: ' || $3 WHERE agent=$1 AND task=$2",
                       agent, task, why[:120])


# ------------------------------------------------------------------ the tasks
async def say(conn, agent: str, text: str, **kw) -> int:
    """An agent posts to Telegram on its own (no-op if Telegram is not set up). Never raises."""
    try:
        from html import escape  # noqa: F401
        from app.integrations import telegram
        return await telegram.agent_say(conn, agent, text, **kw)
    except Exception:  # noqa: BLE001
        log.warning("agent_say failed for %s", agent)
        return 0


async def _job(conn, agent: str, template: str, args: dict, goal: str) -> uuid.UUID:
    return await runner.create_job(conn, template=template, args=args, principal=agent_principal(agent), goal=goal)


async def tracker_watch_orders(conn) -> tuple[str, list]:
    pos = await conn.fetch("SELECT id, item, need_by, promised_date, state FROM purchase_orders WHERE status='open' ORDER BY need_by")
    if not pos:
        return "No open orders", []
    jobs = [await _job(conn, "tracker", "tracker_watch", {"po_ids": [str(p["id"]) for p in pos]}, "Morning check of open orders")]
    # pending work: chase by follow-up priority (tracker.followup_priority writes tier and cadence into the order's state).
    # Aggressive = every 2 days and firm; steady = every 4 days; relaxed = weekly and only once it looks late.
    # Orders not ranked yet fall back to the old rule: looks late and not chased in 2 days. A person approves every email.
    drafted = []
    for p in pos:
        st = p["state"] or {}
        looks_late = p["promised_date"] > p["need_by"] or float(st.get("p_late", 0)) > 0.5
        active = st.get("chase_active")
        if not (looks_late if active is None else active):
            continue
        every = int(st.get("chase_every_days", 2) or 2)
        tone_text = str(st.get("chase_tone", "polite"))
        tone = "firm" if tone_text.startswith("firm") else "polite"
        waiting = await conn.fetchval(
            "SELECT 1 FROM approvals WHERE status='pending' AND action='send_followup' AND payload->>'po_id'=$1", str(p["id"]))
        recent = await conn.fetchval(
            "SELECT 1 FROM vendor_messages WHERE po_id=$1 AND direction='out' AND at > now() - make_interval(days => $2)", p["id"], every)
        if waiting or recent:
            continue
        jobs.append(await _job(conn, "tracker", "single", {"skill": "tracker.followups", "input": {"po_id": str(p["id"]), "tone": tone}},
                               f"Chase {p['item']}"))
        drafted.append(p["item"])
        from html import escape
        tier = st.get("tier")
        late = (p["promised_date"] - p["need_by"]).days + float(st.get("belief_slip", 0))
        head = (f"{escape(p['item'])} looks about {max(1, round(late))} days late." if looks_late
                else f"{escape(p['item'])} is a long-lead item and its window to chase has opened.")
        prio = f" Follow-up priority: {tier}, every {every} days." if tier else ""
        extra = " Two chases have gone unanswered: worth a phone call." if "person" in tone_text else ""
        await say(conn, "tracker", f"{head}{prio} I drafted a {tone} chase email; the approval card follows.{extra}",
                  roles=["Procurement manager"])
    s = f"Checked {len(pos)} order(s)"
    if drafted:
        s += f"; drafted follow-up for {', '.join(drafted)} (waiting for approval)"
    return s, jobs


async def auditor_bid_sweep(conn) -> tuple[str, list]:
    rows = await conn.fetch(
        """SELECT p.id, p.name,
                  (SELECT max(d.created_at) FROM bids b JOIN documents d ON d.id=b.document_id WHERE b.package_id=p.id) last_bid,
                  (SELECT max(d.created_at) FROM documents d WHERE d.project_id=p.project_id AND d.kind='spec') last_spec,
                  (SELECT max(j.created_at) FROM jobs j JOIN job_steps s ON s.job_id=j.id
                     WHERE s.skill_id='auditor.bid_leveling' AND s.input->>'package_id'=p.id::text) last_check,
                  (SELECT max(j.created_at) FROM jobs j JOIN job_steps s ON s.job_id=j.id
                     WHERE s.skill_id='auditor.compliance' AND s.input->>'package_id'=p.id::text) last_compliance
           FROM packages p""")
    jobs, done = [], []
    for r in rows:
        if r["last_bid"] and (r["last_check"] is None or r["last_bid"] > r["last_check"]):
            jobs.append(await _job(conn, "auditor", "check_bids", {"package_id": str(r["id"])}, f"Audit bids: {r['name']}"))
            done.append(f"audited {r['name']}")
            from html import escape
            n = await conn.fetchval("SELECT count(*) FROM bids WHERE package_id=$1", r["id"])
            await say(conn, "auditor", f"New or changed bids in {escape(r['name'])}: auditing all {n} now. I'll report cover-bid signs and gaps.")
        newest = max([x for x in (r["last_bid"], r["last_spec"]) if x], default=None)
        if r["last_spec"] and newest and (r["last_compliance"] is None or newest > r["last_compliance"]):
            jobs.append(await _job(conn, "auditor", "single", {"skill": "auditor.compliance", "input": {"package_id": str(r["id"])}},
                                   f"Spec check: {r['name']}"))
            done.append(f"spec-checked {r['name']}")
    return ("; ".join(done) if done else f"{len(rows)} package(s) up to date"), jobs


async def herald_push(conn) -> tuple[str, list]:
    try:
        from app.integrations import telegram
    except ImportError:
        return "", []
    if not telegram.configured():
        return "", []
    sent = 0
    for a in await conn.fetch("SELECT id FROM approvals WHERE status='pending' AND pushed_at IS NULL ORDER BY created_at LIMIT 10"):
        n = await telegram.notify_approval(conn, a["id"])
        await conn.execute("UPDATE approvals SET pushed_at=now() WHERE id=$1", a["id"])
        sent += n
    # finished agent/Telegram work: one line each
    for j in await conn.fetch(
            """SELECT id, goal, status FROM jobs WHERE notified_at IS NULL AND status IN ('done','failed','waiting_human')
               AND created_at > now() - interval '1 day' AND (principal->>'kind'='system' OR goal LIKE '%Telegram%') ORDER BY created_at LIMIT 10"""):
        found = await conn.fetchval("SELECT count(*) FROM findings WHERE job_id=$1 AND needs_human", j["id"])
        if j["goal"] != "Morning check of open orders" or found:
            icon = {"done": "✅", "failed": "⚠️", "waiting_human": "🟡"}[j["status"]]
            owner = await conn.fetchval("SELECT split_part(skill_id,'.',1) FROM job_steps WHERE job_id=$1 ORDER BY step_key LIMIT 1", j["id"])
            sent += await telegram.notify(conn, f"{icon} <b>{j['goal']}</b>: {j['status'].replace('_', ' ')}"
                                                + (f" · {found} finding(s) need you" if found else ""), agent=owner or "herald")
        await conn.execute("UPDATE jobs SET notified_at=now() WHERE id=$1", j["id"])
    return (f"Sent {sent} message(s)" if sent else ""), []


async def herald_digest(conn) -> tuple[str, list]:
    pending = await conn.fetchval("SELECT count(*) FROM approvals WHERE status='pending'")
    findings = await conn.fetchval("SELECT count(*) FROM findings WHERE status='open' AND needs_human")
    late = await conn.fetchval("SELECT count(*) FROM purchase_orders WHERE status='open' AND (promised_date > need_by OR (state->>'p_late')::numeric > 0.5)")
    woke = await conn.fetchval("SELECT count(*) FROM agent_wakeups WHERE at > now() - interval '1 day' AND status <> 'idle'")
    text = (f"☀️ <b>Countercheck this morning</b>\n{pending} waiting for your approval\n{findings} finding(s) need a look\n"
            f"{late} order(s) at risk\nAgents woke up {woke} time(s) in the last 24 h")
    try:
        from app.integrations import telegram
        n = await telegram.notify(conn, text) if telegram.configured() else 0
    except ImportError:
        n = 0
    return f"Digest: {pending} approvals, {findings} findings, {late} orders at risk" + (f" → {n} chat(s)" if n else ""), []


async def scout_vendor_sweep(conn) -> tuple[str, list]:
    pkgs = await conn.fetch("SELECT id, name FROM packages WHERE stage IN ('rfq','bids_in')")
    jobs = [await _job(conn, "scout", "single", {"skill": "scout.vendor_discovery", "input": {"package_id": str(p["id"])}},
                       f"Find vendors: {p['name']}") for p in pkgs]
    if pkgs:
        await say(conn, "scout", f"Looking for new vendors for {len(pkgs)} open package(s).")
    return f"Searching vendors for {len(pkgs)} package(s)", jobs


TASKS = {("tracker", "watch_orders"): tracker_watch_orders, ("auditor", "bid_sweep"): auditor_bid_sweep,
         ("herald", "push"): herald_push, ("herald", "digest"): herald_digest, ("scout", "vendor_sweep"): scout_vendor_sweep}


async def run_task(conn, agent: str, task: str, reason: str, why: str | None = None) -> str:
    fn = TASKS[(agent, task)]
    try:
        summary, jobs = await fn(conn)
        status = "ok" if (jobs or summary) else "idle"
    except Exception as e:  # noqa: BLE001
        log.exception("agent task %s.%s failed", agent, task)
        summary, jobs, status = f"failed: {type(e).__name__}", [], "error"
    await conn.execute("UPDATE agent_schedules SET last_run_at=now(), last_summary=$3, last_status=$4 WHERE agent=$1 AND task=$2",
                       agent, task, summary or "nothing to do", status)
    if status != "idle" and not (agent == "herald" and task == "push" and not summary):
        await record(conn, agent, task, reason, why, summary, jobs, status)
    return summary


async def scheduler_loop(stop: asyncio.Event) -> None:
    from app.db.pool import pool
    async with pool().acquire() as c:
        await ensure_schedules(c)
        resumed = await c.fetchval("SELECT count(*) FROM job_steps WHERE status='running' AND locked_until < now()")
        if resumed:
            await record(c, "conductor", "recover", "restart", "server restarted",
                         f"Picked up {resumed} unfinished step(s) after a restart")
    while not stop.is_set():
        try:
            async with pool().acquire() as c:
                async with c.transaction():
                    due = await c.fetch(
                        """SELECT agent, task, every_minutes, last_status FROM agent_schedules
                           WHERE enabled AND next_run_at <= now() ORDER BY next_run_at LIMIT 5 FOR UPDATE SKIP LOCKED""")
                    for d in due:
                        await c.execute("UPDATE agent_schedules SET next_run_at=now() + make_interval(mins => $3) WHERE agent=$1 AND task=$2",
                                        d["agent"], d["task"], d["every_minutes"])
                for d in due:
                    st = d["last_status"] or ""
                    event = st.startswith("triggered: ")
                    await run_task(c, d["agent"], d["task"], "event" if event else "schedule", st[11:] if event else None)
        except Exception:  # noqa: BLE001
            log.exception("scheduler loop error")
        try:
            await asyncio.wait_for(stop.wait(), timeout=5)
        except asyncio.TimeoutError:
            pass


def next_in(minutes: int):
    return clock.now() + timedelta(minutes=minutes)
