"""Conductor templates + the job loop + outbox and herald loops. All state lives in Postgres.

Agents never call each other: the Conductor writes job_steps rows; this loop claims ready steps with
FOR UPDATE SKIP LOCKED, runs them through the harness, saves outputs, and marks dependents ready.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from datetime import timedelta
from typing import Any

import asyncpg

from app.db import ledger
from app.db.pool import pool
from app.harness import core
from app.jobs import bus, clock

log = logging.getLogger("countercheck.jobs")
WORKER_ID = f"api-{os.getpid()}"

APPROVAL_ACTIONS = {"award", "send_question", "send_followup", "follow_up_firm", "escalate", "expedite", "alt_quote_or_switch", "equivalent_search"}

def _tracker_watch(a: dict) -> list[dict]:
    steps = []
    if "tracker.lead_time" in core.REGISTRY:
        steps.append({"key": "lt", "skill": "tracker.lead_time", "input": {}, "depends_on": []})
    dep = ["lt"] if steps else []
    steps.append({"key": "cp", "skill": "tracker.critical_items", "input": {}, "depends_on": dep})
    if "tracker.followup_priority" in core.REGISTRY:   # rank who to chase hardest; Tracker applies the cadence
        steps.append({"key": "fp", "skill": "tracker.followup_priority", "input": {}, "depends_on": ["cp"]})
    if "records.link" in core.REGISTRY:   # re-link GRNs, invoices and emails to each order on every wake-up
        steps.append({"key": "rl", "skill": "records.link", "input": {}, "depends_on": []})
    steps += [{"key": f"n{i + 1}", "skill": "tracker.next_action", "input": {"po_id": po}, "depends_on": dep}
              for i, po in enumerate(a["po_ids"])]
    return steps


TEMPLATES: dict[str, Any] = {
    "check_bids": lambda a: [
        {"key": "s1", "skill": "auditor.bid_leveling", "input": {"package_id": a["package_id"]}, "depends_on": []},
        {"key": "s2", "skill": "auditor.cartel_lens", "input": {"package_id": a["package_id"]}, "depends_on": ["s1"]},
        {"key": "s3", "skill": "auditor.one_question", "input": {"package_id": a["package_id"]}, "depends_on": ["s1"]},
        # the award card reads the three above (plus compliance and track record if they ran) into one recommendation
        *([{"key": "s4", "skill": "auditor.award", "input": {"package_id": a["package_id"]}, "depends_on": ["s1", "s2", "s3"]}]
          if "auditor.award" in core.REGISTRY else []),
    ],
    "read_reply": lambda a: [
        {"key": "s1", "skill": "auditor.one_question",
         "input": {"package_id": a["package_id"], "reply_text": a["reply_text"], "known": a.get("known", {})}, "depends_on": []},
    ],
    "single": lambda a: [   # run one skill as a job, so it is traced and shows in Anatomy
        {"key": "s1", "skill": a["skill"], "input": a.get("input", {}), "depends_on": []},
    ],
    "tracker_watch": lambda a: _tracker_watch(a),   # what Tracker runs when it wakes up
    "watch_orders": lambda a: [
        {"key": f"s{i + 1}", "skill": "tracker.next_action", "input": {"po_id": po}, "depends_on": []}
        for i, po in enumerate(a["po_ids"])
    ],
}


async def create_job(conn: asyncpg.Connection, *, template: str, args: dict, principal: core.Principal,
                     goal: str | None = None, project_id=None) -> uuid.UUID:
    if template not in TEMPLATES:
        raise ValueError(f"unknown template {template}; choose from {sorted(TEMPLATES)}")
    steps = TEMPLATES[template](args)
    for s in steps:   # validate: every skill exists and the caller may run it
        if s["skill"] not in core.REGISTRY:
            raise ValueError(f"plan uses unknown skill {s['skill']}")
        if await core.access_level(conn, principal, s["skill"]) < 2:
            raise core.Forbidden(f"you may not run {s['skill']}")
    async with conn.transaction():
        job = await conn.fetchval(
            "INSERT INTO jobs (project_id, goal, template, status, principal) VALUES ($1,$2,$3,'queued',$4) RETURNING id",
            project_id, goal or template, template, principal.as_json())
        for s in steps:
            idem = core.idempotency_key(job, s["key"], s["skill"], s["input"])
            await conn.execute(
                """INSERT INTO job_steps (job_id, step_key, skill_id, input, depends_on, status, idempotency_key)
                   VALUES ($1,$2,$3,$4,$5,$6,$7)""",
                job, s["key"], s["skill"], s["input"], s["depends_on"], "ready" if not s["depends_on"] else "pending", idem)
        await ledger.append(conn, actor_type=principal.kind, actor_id=principal.id, event_type="job_created",
                            subject=str(job), payload={"template": template, "steps": [s["key"] for s in steps]}, project_id=project_id)
    await bus.publish(job, {"type": "job_created", "template": template, "steps": [s["key"] for s in steps]})
    return job


CLAIM_SQL = """
WITH next AS (
  SELECT s.id FROM job_steps s JOIN jobs j ON j.id = s.job_id
  WHERE s.status = 'ready' AND j.status IN ('queued','running','waiting_human')
  ORDER BY s.created_at
  FOR UPDATE OF s SKIP LOCKED LIMIT 1)
UPDATE job_steps s SET status='running', locked_by=$1, locked_until=now() + interval '2 minutes', attempt=attempt+1
FROM next WHERE s.id = next.id RETURNING s.*"""


def _resolve(value: Any, outputs: dict[str, Any]) -> Any:
    """Replace '$s1.result.x' references with saved outputs of earlier steps."""
    if isinstance(value, str) and value.startswith("$s"):
        key, *path = value[1:].split(".")
        cur: Any = outputs[key]
        for p in path:
            cur = cur[p]
        return cur
    if isinstance(value, dict):
        return {k: _resolve(v, outputs) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve(v, outputs) for v in value]
    return value


async def run_one(conn: asyncpg.Connection) -> bool:
    step = await conn.fetchrow(CLAIM_SQL, WORKER_ID)
    if step is None:
        return False
    job = await conn.fetchrow("SELECT * FROM jobs WHERE id=$1", step["job_id"])
    await conn.execute("UPDATE jobs SET status='running', updated_at=now() WHERE id=$1 AND status='queued'", job["id"])
    p = job["principal"]
    principal = core.Principal(p["kind"], p["id"], p.get("role_id"), p.get("name", ""))
    outputs = {r["step_key"]: r["output"] for r in await conn.fetch(
        "SELECT step_key, output FROM job_steps WHERE job_id=$1 AND status='done'", job["id"])}
    await bus.publish(job["id"], {"type": "step_start", "step": step["step_key"], "skill": step["skill_id"]})
    try:
        env = await core.run(step["skill_id"], _resolve(step["input"], outputs), principal, job_id=job["id"],
                             step_id=step["id"], idem=step["idempotency_key"], conn=conn)
    except Exception as e:  # noqa: BLE001
        failed = step["attempt"] >= 3
        await conn.execute("UPDATE job_steps SET status=$2, error=$3, locked_by=NULL WHERE id=$1",
                           step["id"], "failed" if failed else "ready", str(e)[:500])
        if failed:
            await conn.execute("UPDATE jobs SET status='failed', updated_at=now() WHERE id=$1", job["id"])
        await bus.publish(job["id"], {"type": "step_error", "step": step["step_key"], "error": str(e)[:200]})
        log.exception("step failed")
        return True

    out = json.loads(env.model_dump_json())
    async with conn.transaction():
        await conn.execute("UPDATE job_steps SET status='done', output=$2, finished_at=now(), locked_by=NULL WHERE id=$1",
                           step["id"], out)
        finding_id = None
        if env.needs_human or env.meta.get("proposal"):
            title = env.reason or f"{step['skill_id']} has a proposal"
            finding_id = await conn.fetchval(
                """INSERT INTO findings (job_id, step_id, project_id, skill_id, kind, title, payload, confidence, needs_human, reason, sources)
                   VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11) RETURNING id""",
                job["id"], step["id"], job["project_id"], step["skill_id"], step["skill_id"].split(".")[1], title,
                {"decision": env.meta.get("decision"), "proposal": env.meta.get("proposal")}, env.confidence,
                env.needs_human, env.reason, out["sources"])
        prop = env.meta.get("proposal")
        if prop and prop.get("action") in APPROVAL_ACTIONS:
            await conn.execute(
                "INSERT INTO approvals (finding_id, job_id, step_id, action, payload) VALUES ($1,$2,$3,$4,$5)",
                finding_id, job["id"], step["id"], prop["action"], prop.get("payload") or {})
        if finding_id and env.needs_human:
            await conn.execute("INSERT INTO notifications (finding_id, level, escalate_at) VALUES ($1, 0, $2)",
                               finding_id, clock.now() + timedelta(hours=4))
        # dependents whose dependencies are all done become ready
        await conn.execute(
            """UPDATE job_steps s SET status='ready' WHERE s.job_id=$1 AND s.status='pending' AND NOT EXISTS (
                 SELECT 1 FROM job_steps d WHERE d.job_id=s.job_id AND d.step_key = ANY(s.depends_on) AND d.status <> 'done')""",
            job["id"])
        left = await conn.fetchval("SELECT count(*) FROM job_steps WHERE job_id=$1 AND status NOT IN ('done','failed')", job["id"])
        if left == 0:
            pending = await conn.fetchval("SELECT count(*) FROM approvals WHERE job_id=$1 AND status='pending'", job["id"])
            await conn.execute("UPDATE jobs SET status=$2, updated_at=now() WHERE id=$1", job["id"],
                               "waiting_human" if pending else "done")
    await bus.publish(job["id"], {"type": "step_done", "step": step["step_key"], "skill": step["skill_id"],
                                  "needs_human": env.needs_human, "confidence": env.confidence, "finding_id": str(finding_id) if finding_id else None})
    return True


async def job_loop(stop: asyncio.Event) -> None:
    async with pool().acquire() as c:   # crash recovery: expired locks go back to ready
        await c.execute("UPDATE job_steps SET status='ready', locked_by=NULL WHERE status='running' AND locked_until < now()")
    while not stop.is_set():
        try:
            async with pool().acquire() as c:
                worked = await run_one(c)
        except Exception:  # noqa: BLE001
            log.exception("job loop error"); worked = False
        if not worked:
            try:
                await asyncio.wait_for(stop.wait(), timeout=0.5)
            except asyncio.TimeoutError:
                pass


async def outbox_loop(stop: asyncio.Event) -> None:
    """'Sends' approved messages exactly once. Demo: writes them to vendor_messages instead of real email."""
    while not stop.is_set():
        try:
            async with pool().acquire() as c, c.transaction():
                rows = await c.fetch("SELECT * FROM outbox WHERE status='pending' ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 5")
                for r in rows:
                    p = r["payload"]
                    delivery = None
                    if r["kind"] == "email" and p.get("vendor_id"):
                        from app.integrations import gmail
                        to = p.get("to_email") or p.get("email") or ""
                        res = await gmail.send_outbox_email(c, {**p, "to": to})
                        # sent = really emailed; blocked = not on the allow-list; failed = Gmail said no; simulated = Gmail not set up
                        delivery = {"sent": "sent", "blocked": "blocked", "error": "failed"}.get(res["status"], "simulated")
                        if res["status"] != "sent":
                            log.warning("email to %s not sent: %s (%s)", to, res["status"], res.get("reason"))
                        await c.execute(
                            """INSERT INTO vendor_messages (vendor_id, po_id, package_id, direction, body, to_email, subject, delivery,
                                                            gmail_message_id, gmail_thread_id, delivery_note)
                               VALUES ($1,$2,$3,'out',$4,$5,$6,$7,$8,$9,$10)""",
                            uuid.UUID(p["vendor_id"]), uuid.UUID(p["po_id"]) if p.get("po_id") else None,
                            uuid.UUID(p["package_id"]) if p.get("package_id") else None, p.get("text", ""),
                            to, p.get("subject") or "Question about your offer", delivery, res.get("message_id"), res.get("thread_id"),
                            res.get("reason"))
                    await c.execute("UPDATE outbox SET status='sent', sent_at=now(), attempts=attempts+1 WHERE id=$1", r["id"])
                    await ledger.append(c, actor_type="system", actor_id="outbox", event_type="message_sent",
                                        subject=str(r["id"]), payload={"kind": r["kind"], "to": p.get("to"), "delivery": delivery})
                    await bus.publish(None, {"type": "message_sent", "outbox_id": str(r["id"]), "to": p.get("to")})
        except Exception:  # noqa: BLE001
            log.exception("outbox loop error")
        try:
            await asyncio.wait_for(stop.wait(), timeout=2)
        except asyncio.TimeoutError:
            pass


async def herald_loop(stop: asyncio.Event) -> None:
    """Moves unanswered notifications one level up after their escalate_at time."""
    while not stop.is_set():
        try:
            async with pool().acquire() as c:
                n = await c.execute(
                    "UPDATE notifications SET level=level+1, escalate_at=$1 WHERE status='open' AND escalate_at < $2",
                    clock.now() + timedelta(hours=4), clock.now())
                if n and not n.endswith(" 0"):
                    await bus.publish(None, {"type": "escalated", "detail": n})
        except Exception:  # noqa: BLE001
            log.exception("herald loop error")
        try:
            await asyncio.wait_for(stop.wait(), timeout=15)
        except asyncio.TimeoutError:
            pass
