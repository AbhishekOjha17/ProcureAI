"""REST API for the web app. Every skill call goes through harness.run (same checks as MCP)."""
from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse

from app.auth.deps import can_approve, current_principal, login, require_admin
from app.config import settings
from app.db import ledger
from app.db.pool import pool
from app.harness import core
from app.jobs import bus, clock, runner
from app.models.runtime import models

router = APIRouter(prefix="/api/v1")


def _j(rows) -> list[dict]:
    return [json.loads(json.dumps(dict(r), default=str)) for r in rows]


# ------------------------------------------------------------------ auth / health
class LoginIn(BaseModel):
    email: str
    password: str


@router.post("/auth/login")
async def auth_login(body: LoginIn):
    return await login(body.email, body.password)


@router.get("/auth/me")
async def auth_me(p: core.Principal = Depends(current_principal)):
    return p.as_json()


@router.get("/healthz")
async def healthz():
    m = models()
    db = "ok"
    try:
        async with pool().acquire() as c:
            await c.fetchval("SELECT 1")
    except Exception as e:  # noqa: BLE001
        db = f"error: {e}"
    degraded = any(v != "ok" for v in m.status.values())
    return {"ok": db == "ok", "db": db, "models": "degraded" if degraded else "ok", "model_status": m.status,
            "clock": clock.now().isoformat(), "demo_mode": settings().demo_mode}


# ------------------------------------------------------------------ skills
@router.get("/skills")
async def list_skills(p: core.Principal = Depends(current_principal)):
    async with pool().acquire() as c:
        out = []
        for m in core.REGISTRY.values():
            out.append({"id": m.id, "agent": m.agent, "description": m.description, "status": m.status, "label": m.label,
                        "level": await core.access_level(c, p, m.id), "input_schema": m.input_model.model_json_schema()})
    return out


@router.post("/skills/{skill_id}/run")
async def run_skill(skill_id: str, body: dict[str, Any], p: core.Principal = Depends(current_principal)):
    try:
        env = await core.run(skill_id, body, p)
    except core.Forbidden as e:
        raise HTTPException(403, str(e))
    except KeyError as e:
        raise HTTPException(404, str(e))
    return json.loads(env.model_dump_json())


# ------------------------------------------------------------------ projects / packages / POs
@router.get("/projects")
async def projects(p: core.Principal = Depends(current_principal)):
    async with pool().acquire() as c:
        return _j(await c.fetch("SELECT id, name, meta FROM projects ORDER BY name"))


async def _prices_hidden(c, p: core.Principal) -> bool:
    if p.kind == "system" or not p.role_id:
        return False
    v = await c.fetchval("SELECT value FROM role_data_scopes WHERE role_id=$1 AND scope='vendor_prices'", uuid.UUID(p.role_id))
    return v == "hidden"


@router.get("/packages")
async def packages(p: core.Principal = Depends(current_principal)):
    async with pool().acquire() as c:
        return _j(await c.fetch("SELECT id, project_id, name, stage, need_by, estimate_inr FROM packages ORDER BY name"))


@router.get("/packages/{package_id}")
async def package(package_id: uuid.UUID, p: core.Principal = Depends(current_principal)):
    async with pool().acquire() as c:
        pkg = await c.fetchrow("SELECT id, project_id, name, stage, need_by, estimate_inr, rfq_text FROM packages WHERE id=$1", package_id)
        if pkg is None:
            raise HTTPException(404, "package not found")
        bids = _j(await c.fetch(
            """SELECT b.id, v.short, v.name vendor, b.total, d.filename, d.id document_id, d.pdf_meta
               FROM bids b JOIN vendors v ON v.id=b.vendor_id LEFT JOIN documents d ON d.id=b.document_id
               WHERE b.package_id=$1 ORDER BY v.short""", package_id))
        if await _prices_hidden(c, p):
            for b in bids:
                b["total"] = None; b["hidden_reason"] = "hidden for your role"
        msgs = _j(await c.fetch("SELECT direction, body, hedge, at FROM vendor_messages WHERE package_id=$1 ORDER BY at", package_id))
    return {**_j([pkg])[0], "bids": bids, "messages": msgs}


@router.get("/documents/{doc_id}/pdf")
async def document_pdf(doc_id: uuid.UUID, p: core.Principal = Depends(current_principal)):
    from fastapi.responses import Response
    async with pool().acquire() as c:
        d = await c.fetchrow("SELECT filename, content FROM documents WHERE id=$1", doc_id)
    if d is None:
        raise HTTPException(404)
    return Response(bytes(d["content"]), media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="{d["filename"]}"'})


@router.get("/purchase-orders")
async def purchase_orders(p: core.Principal = Depends(current_principal)):
    async with pool().acquire() as c:
        return _j(await c.fetch(
            """SELECT po.id, po.item, v.name vendor, v.short, po.amount_inr, po.need_by, po.promised_date, po.criticality, po.status, po.state
               FROM purchase_orders po JOIN vendors v ON v.id=po.vendor_id ORDER BY po.need_by"""))


# ------------------------------------------------------------------ jobs
class JobIn(BaseModel):
    template: str
    args: dict[str, Any] = {}
    goal: str | None = None


@router.post("/jobs", status_code=202)
async def create_job(body: JobIn, p: core.Principal = Depends(current_principal)):
    async with pool().acquire() as c:
        project_id = None
        if body.args.get("package_id"):
            project_id = await c.fetchval("SELECT project_id FROM packages WHERE id=$1", uuid.UUID(body.args["package_id"]))
        if body.template == "watch_orders" and not body.args.get("po_ids"):
            body.args["po_ids"] = [str(r["id"]) for r in await c.fetch("SELECT id FROM purchase_orders WHERE status='open'")]
        try:
            job = await runner.create_job(c, template=body.template, args=body.args, principal=p, goal=body.goal, project_id=project_id)
        except core.Forbidden as e:
            raise HTTPException(403, str(e))
        except ValueError as e:
            raise HTTPException(400, str(e))
    return {"job_id": str(job)}


@router.get("/jobs")
async def jobs(p: core.Principal = Depends(current_principal), limit: int = 20):
    async with pool().acquire() as c:
        return _j(await c.fetch("SELECT id, goal, template, status, principal, created_at, updated_at FROM jobs ORDER BY created_at DESC LIMIT $1", limit))


@router.get("/jobs/{job_id}")
async def job(job_id: uuid.UUID, p: core.Principal = Depends(current_principal)):
    async with pool().acquire() as c:
        j = await c.fetchrow("SELECT * FROM jobs WHERE id=$1", job_id)
        if j is None:
            raise HTTPException(404)
        steps = _j(await c.fetch("SELECT id, step_key, skill_id, input, depends_on, status, attempt, output, error, finished_at FROM job_steps WHERE job_id=$1 ORDER BY step_key", job_id))
    return {**_j([j])[0], "steps": steps}


@router.get("/jobs/{job_id}/spans")
async def job_spans(job_id: uuid.UUID, p: core.Principal = Depends(current_principal)):
    """Everything the Agent Anatomy page draws: lanes, timings, decisions, plus LLM usage."""
    async with pool().acquire() as c:
        spans = _j(await c.fetch("SELECT * FROM trace_spans WHERE job_id=$1 ORDER BY started_at", job_id))
        llm = _j(await c.fetch("SELECT provider, model, task, tokens_in, tokens_out, cache_hit, replay, latency_ms, error FROM llm_calls WHERE job_id=$1 ORDER BY at", job_id))
    return {"spans": spans, "llm_calls": llm}


# ------------------------------------------------------------------ findings / approvals
@router.get("/findings")
async def findings(status: str = "open", p: core.Principal = Depends(current_principal)):
    async with pool().acquire() as c:
        return _j(await c.fetch("SELECT * FROM findings WHERE status=$1 ORDER BY created_at DESC LIMIT 100", status))


@router.get("/approvals")
async def approvals(pending: bool = True, p: core.Principal = Depends(current_principal)):
    async with pool().acquire() as c:
        q = "SELECT a.*, f.skill_id, f.title FROM approvals a LEFT JOIN findings f ON f.id=a.finding_id"
        q += " WHERE a.status='pending'" if pending else ""
        return _j(await c.fetch(q + " ORDER BY a.created_at DESC"))


class DecisionIn(BaseModel):
    reason: str | None = None


@router.post("/approvals/{approval_id}/{decision}")
async def decide(approval_id: uuid.UUID, decision: str, body: DecisionIn | None = None, p: core.Principal = Depends(current_principal)):
    if decision not in ("approve", "reject"):
        raise HTTPException(404)
    async with pool().acquire() as c:
        a = await c.fetchrow("SELECT a.*, f.skill_id, s.input step_input FROM approvals a LEFT JOIN findings f ON f.id=a.finding_id "
                             "LEFT JOIN job_steps s ON s.id=a.step_id WHERE a.id=$1", approval_id)
        if a is None:
            raise HTTPException(404)
        if a["status"] != "pending":
            return {"status": a["status"], "note": "already decided"}
        if not await can_approve(p, a["skill_id"] or ""):
            raise HTTPException(403, "you need level 3 (Run + approve) on this skill")
        async with c.transaction():
            if decision == "reject":
                await c.execute("UPDATE approvals SET status='rejected', reason=$2, decided_at=now() WHERE id=$1",
                                approval_id, body.reason if body else None)
            else:
                await c.execute("UPDATE approvals SET status='approved', approved_by=array_append(approved_by, $2::uuid), decided_at=now() WHERE id=$1",
                                approval_id, uuid.UUID(p.id) if p.kind == "user" else None)
                payload = dict(a["payload"] or {})
                if a["action"] == "send_question":
                    pkg = (a["step_input"] or {}).get("package_id")
                    vendor = await c.fetchrow("SELECT id, email FROM vendors WHERE name=$1", payload.get("to"))
                    out = {"to": payload.get("to"), "email": vendor["email"] if vendor else None, "text": payload.get("text"),
                           "vendor_id": str(vendor["id"]) if vendor else None, "package_id": pkg, "about": payload.get("about")}
                    await c.execute("INSERT INTO outbox (idempotency_key, kind, payload) VALUES ($1,'email',$2) ON CONFLICT (idempotency_key) DO NOTHING",
                                    f"approval:{approval_id}", out)
            await c.execute("UPDATE findings SET status='resolved' WHERE id=$1", a["finding_id"])
            if a["job_id"]:
                pending = await c.fetchval("SELECT count(*) FROM approvals WHERE job_id=$1 AND status='pending'", a["job_id"])
                if pending == 0:
                    await c.execute("UPDATE jobs SET status='done', updated_at=now() WHERE id=$1 AND status='waiting_human'", a["job_id"])
            await ledger.append(c, actor_type=p.kind, actor_id=p.id, event_type=f"approval_{decision}d", subject=str(approval_id),
                                payload={"action": a["action"]})
    await bus.publish(a["job_id"], {"type": f"approval_{decision}d", "approval_id": str(approval_id)})
    return {"status": "approved" if decision == "approve" else "rejected"}


# ------------------------------------------------------------------ inbound vendor reply (demo: typed in by the presenter)
class InboundIn(BaseModel):
    package_id: str | None = None
    po_id: str | None = None
    vendor_short: str
    body: str


@router.post("/inbound/email")
async def inbound(body: InboundIn, p: core.Principal = Depends(current_principal)):
    h = models().hedge.score(body.body) if models().hedge else {"hedge": None}
    async with pool().acquire() as c:
        v = await c.fetchrow("SELECT id FROM vendors WHERE short=$1", body.vendor_short)
        if v is None:
            raise HTTPException(404, "vendor not found")
        await c.execute("INSERT INTO vendor_messages (vendor_id, po_id, package_id, direction, body, hedge, at) VALUES ($1,$2,$3,'in',$4,$5,$6)",
                        v["id"], uuid.UUID(body.po_id) if body.po_id else None, uuid.UUID(body.package_id) if body.package_id else None,
                        body.body, h.get("hedge"), clock.now())
        job = None
        if body.package_id:
            job = await runner.create_job(c, template="read_reply", args={"package_id": body.package_id, "reply_text": body.body},
                                          principal=core.SYSTEM, goal=f"Read reply from vendor {body.vendor_short}")
    return {"hedge": h, "job_id": str(job) if job else None}


# ------------------------------------------------------------------ live events (SSE)
@router.get("/events/stream")
async def events(request: Request, job: str = Query("all"), p: core.Principal = Depends(current_principal)):
    q = bus.subscribe(job)

    async def gen():
        try:
            if job != "all":   # replay what already happened, so a reconnect never misses spans
                async with pool().acquire() as c:
                    for s in await c.fetch("SELECT span_id, lane, name, status, decision, started_at, ended_at FROM trace_spans WHERE job_id=$1 ORDER BY started_at", uuid.UUID(job)):
                        yield {"event": "span_end", "data": json.dumps(dict(s), default=str)}
            while not await request.is_disconnected():
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=15)
                    yield {"event": ev.get("type", "message"), "data": json.dumps(ev, default=str)}
                except asyncio.TimeoutError:
                    yield {"comment": "keep-alive"}
        finally:
            bus.unsubscribe(job, q)
    return EventSourceResponse(gen())


# ------------------------------------------------------------------ dashboard, ledger, ops, model cards, demo
@router.get("/dashboard/today")
async def dashboard(p: core.Principal = Depends(current_principal)):
    async with pool().acquire() as c:
        return {
            "kpis": {"open_findings": await c.fetchval("SELECT count(*) FROM findings WHERE status='open'"),
                     "pending_approvals": await c.fetchval("SELECT count(*) FROM approvals WHERE status='pending'"),
                     "open_pos": await c.fetchval("SELECT count(*) FROM purchase_orders WHERE status='open'"),
                     "jobs_running": await c.fetchval("SELECT count(*) FROM jobs WHERE status IN ('queued','running')")},
            "needs_you": _j(await c.fetch("SELECT id, skill_id, title, confidence, created_at FROM findings WHERE status='open' AND needs_human ORDER BY created_at DESC LIMIT 10")),
            "jobs": _j(await c.fetch("SELECT id, goal, status, updated_at FROM jobs ORDER BY updated_at DESC LIMIT 10")),
            "ledger": _j(await c.fetch("SELECT at, actor_type, event_type, subject FROM ledger_events ORDER BY id DESC LIMIT 15")),
            "clock": clock.now().isoformat(),
        }


@router.get("/ledger")
async def ledger_list(limit: int = 100, p: core.Principal = Depends(current_principal)):
    async with pool().acquire() as c:
        return _j(await c.fetch("SELECT * FROM ledger_events ORDER BY id DESC LIMIT $1", limit))


@router.get("/ledger/verify")
async def ledger_verify(p: core.Principal = Depends(current_principal)):
    async with pool().acquire() as c:
        return await ledger.verify(c)


@router.get("/ops/usage")
async def ops_usage(p: core.Principal = Depends(current_principal)):
    async with pool().acquire() as c:
        return {"by_provider": _j(await c.fetch(
            """SELECT provider, model, count(*) calls, sum(tokens_in) tokens_in, sum(tokens_out) tokens_out,
                      sum(case when cache_hit then 1 else 0 end) cache_hits, sum(case when error is not null then 1 else 0 end) errors
               FROM llm_calls GROUP BY provider, model ORDER BY calls DESC""")),
                "by_skill": _j(await c.fetch(
            """SELECT f.skill_id, count(*) runs FROM job_steps f WHERE status='done' GROUP BY f.skill_id ORDER BY runs DESC"""))}


@router.get("/models/cards")
async def model_cards():
    m = models()
    return {"status": m.status,
            "pair_model": m.pair.metrics if m.pair else None,
            "next_action": m.policy.metrics if m.policy else None,
            "tender_screens_note": "Price screens alone scored ROC-AUC 0.62 on 155,335 real EU lots (Zenodo 17595875), so no tender-level probability is shown."}


class AdvanceIn(BaseModel):
    days: float = 1


@router.post("/demo/clock/advance")
async def demo_advance(body: AdvanceIn, p: core.Principal = Depends(require_admin)):
    if not settings().demo_mode:
        raise HTTPException(403, "demo mode is off")
    return {"clock": clock.advance(body.days).isoformat()}


# ------------------------------------------------------------------ package: latest results per skill (Package workspace)
@router.get("/packages/{package_id}/latest")
async def package_latest(package_id: uuid.UUID, p: core.Principal = Depends(current_principal)):
    async with pool().acquire() as c:
        rows = await c.fetch(
            """SELECT DISTINCT ON (s.skill_id) s.skill_id, s.output, s.finished_at, s.job_id
               FROM job_steps s WHERE s.status='done' AND s.input->>'package_id' = $1
               ORDER BY s.skill_id, s.finished_at DESC""", str(package_id))
        appr = _j(await c.fetch(
            """SELECT a.id, a.action, a.status, a.payload, a.created_at FROM approvals a JOIN job_steps s ON s.id=a.step_id
               WHERE s.input->>'package_id' = $1 ORDER BY a.created_at DESC LIMIT 5""", str(package_id)))
    return {"results": {r["skill_id"]: {"output": r["output"], "finished_at": str(r["finished_at"]), "job_id": str(r["job_id"])}
                        for r in rows}, "approvals": appr}


# ------------------------------------------------------------------ admin: role x skill grid
@router.get("/admin/access")
async def admin_access(p: core.Principal = Depends(require_admin)):
    async with pool().acquire() as c:
        roles = _j(await c.fetch("SELECT id, name, approval_limit_inr FROM roles ORDER BY name"))
        skills = _j(await c.fetch("SELECT id, agent, name, status FROM skills ORDER BY agent, name"))
        grid = _j(await c.fetch("SELECT role_id, skill_id, level FROM role_skill_access"))
        scopes = _j(await c.fetch("SELECT role_id, scope, value FROM role_data_scopes"))
    return {"roles": roles, "skills": skills, "grid": grid, "scopes": scopes}


class LevelIn(BaseModel):
    level: int


@router.put("/admin/access/{role_id}/{skill_id}")
async def admin_set_level(role_id: uuid.UUID, skill_id: str, body: LevelIn, p: core.Principal = Depends(require_admin)):
    if body.level not in (0, 1, 2, 3):
        raise HTTPException(400, "level must be 0..3")
    async with pool().acquire() as c, c.transaction():
        old = await c.fetchval("SELECT level FROM role_skill_access WHERE role_id=$1 AND skill_id=$2", role_id, skill_id)
        await c.execute("""INSERT INTO role_skill_access VALUES ($1,$2,$3)
                           ON CONFLICT (role_id, skill_id) DO UPDATE SET level=EXCLUDED.level""", role_id, skill_id, body.level)
        await ledger.append(c, actor_type="user", actor_id=p.id, event_type="access_changed", subject=f"{role_id}:{skill_id}",
                            payload={"from": old, "to": body.level})
    return {"ok": True, "from": old, "to": body.level}
