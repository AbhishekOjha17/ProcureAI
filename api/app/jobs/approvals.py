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
    created_po = None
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
            elif a["action"] == "award":
                created_po = await _create_order(c, approval_id, payload, p)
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
    if decision != "reject" and a["action"] == "award" and created_po:
        await _after_award(c, payload, created_po)
    return {"status": "approved" if decision == "approve" else "rejected", "action": a["action"],
            **({"po_id": str(created_po)} if created_po else {})}


async def _create_order(c, approval_id: uuid.UUID, payload: dict, p: core.Principal):
    """An approved award becomes a purchase order (once). Tracker watches every open order, so the chain continues."""
    existing = await c.fetchval("SELECT id FROM purchase_orders WHERE state->>'award_approval'=$1", str(approval_id))
    if existing:
        return existing
    from datetime import date
    po = await c.fetchval(
        """INSERT INTO purchase_orders (package_id, vendor_id, item, amount_inr, need_by, promised_date, criticality, status, state)
           VALUES ($1::uuid, $2::uuid, $3, $4, $5, $6, 0.7, 'open', $7) RETURNING id""",
        payload["package_id"], payload["vendor_id"], payload.get("package") or "Awarded package", payload.get("amount_inr") or 0,
        date.fromisoformat(payload["need_by"]), date.fromisoformat(payload["promised_date"]),
        {"award_approval": str(approval_id), "awarded_bid": payload.get("short"), "override": bool(payload.get("override")),
         "override_reason": payload.get("reason")})
    await c.execute("UPDATE packages SET stage='awarded' WHERE id=$1::uuid", payload["package_id"])
    await ledger.append(c, actor_type=p.kind, actor_id=p.id, event_type="po_created", subject=str(po),
                        payload={"from_award": str(approval_id), "package_id": payload["package_id"], "vendor": payload.get("to"),
                                 "amount_inr": payload.get("amount_inr")})
    return po


async def _after_award(c, payload: dict, po) -> None:
    """Wake Tracker for the new order and tell people. Never raises: the order already exists."""
    try:
        from html import escape
        from app.agents import scheduler
        await scheduler.trigger(c, "tracker", "watch_orders", f"new order from award: {payload.get('package')}")
        await scheduler.say(c, "auditor", f"🏁 Award approved: {escape(str(payload.get('package')))} to {escape(str(payload.get('to')))}. "
                                         f"Order created; Tracker is watching it now.")
    except Exception:  # noqa: BLE001
        pass
