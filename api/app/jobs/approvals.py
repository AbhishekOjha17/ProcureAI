"""Approve or reject a waiting action. One function, used by the web app AND the Telegram bot, so the checks are identical."""
from __future__ import annotations

import uuid

from app.auth.deps import can_approve
from app.db import ledger
from app.harness import core
from app.jobs import bus


async def decide_approval(c, approval_id: uuid.UUID, p: core.Principal, decision: str, reason: str | None = None) -> dict:
    """decision = approve | reject. Raises LookupError (no such approval) or PermissionError (level too low)."""
    a = await c.fetchrow("SELECT a.*, f.skill_id, s.input step_input FROM approvals a LEFT JOIN findings f ON f.id=a.finding_id "
                         "LEFT JOIN job_steps s ON s.id=a.step_id WHERE a.id=$1", approval_id)
    if a is None:
        raise LookupError(str(approval_id))
    if a["status"] != "pending":
        return {"status": a["status"], "note": "already decided"}
    if not await can_approve(p, a["skill_id"] or ""):
        raise PermissionError("you need level 3 (Run + approve) on this skill")
    async with c.transaction():
        if decision == "reject":
            await c.execute("UPDATE approvals SET status='rejected', reason=$2, decided_at=now() WHERE id=$1", approval_id, reason)
        else:
            await c.execute("UPDATE approvals SET status='approved', approved_by=array_append(approved_by, $2::uuid), decided_at=now() WHERE id=$1",
                            approval_id, uuid.UUID(p.id) if p.kind == "user" else None)
            payload = dict(a["payload"] or {})
            if a["action"] == "send_question":
                pkg = (a["step_input"] or {}).get("package_id")
                vendor = await c.fetchrow("SELECT id, email FROM vendors WHERE name=$1", payload.get("to"))
                out = {"to": payload.get("to"), "email": vendor["email"] if vendor else None, "text": payload.get("text"),
                       "subject": payload.get("subject") or "Question about your offer: LT switchgear package",
                       "vendor_id": str(vendor["id"]) if vendor else None, "package_id": pkg, "about": payload.get("about")}
                spec = await c.fetchval("""SELECT d.id FROM documents d JOIN packages p ON p.project_id=d.project_id
                                           WHERE p.id=$1::uuid AND d.kind='spec' ORDER BY d.created_at DESC LIMIT 1""", pkg) if pkg else None
                if spec:   # our own specification goes along, so the vendor answers against the right clause
                    out["attach"] = [{"kind": "document", "document_id": str(spec)}]
                await c.execute("INSERT INTO outbox (idempotency_key, kind, payload) VALUES ($1,'email',$2) ON CONFLICT (idempotency_key) DO NOTHING",
                                f"approval:{approval_id}", out)
            elif a["action"] == "send_followup":
                await c.execute("INSERT INTO outbox (idempotency_key, kind, payload) VALUES ($1,'email',$2) ON CONFLICT (idempotency_key) DO NOTHING",
                                f"approval:{approval_id}", payload)
        await c.execute("UPDATE findings SET status='resolved' WHERE id=$1", a["finding_id"])
        if a["job_id"]:
            pending = await c.fetchval("SELECT count(*) FROM approvals WHERE job_id=$1 AND status='pending'", a["job_id"])
            if pending == 0:
                await c.execute("UPDATE jobs SET status='done', updated_at=now() WHERE id=$1 AND status='waiting_human'", a["job_id"])
        await ledger.append(c, actor_type=p.kind, actor_id=p.id, event_type=f"approval_{decision}d", subject=str(approval_id),
                            payload={"action": a["action"]})
    await bus.publish(a["job_id"], {"type": f"approval_{decision}d", "approval_id": str(approval_id)})
    return {"status": "approved" if decision == "approve" else "rejected", "action": a["action"]}
