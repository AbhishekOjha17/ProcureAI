"""REST API for the web app. Every skill call goes through harness.run (same checks as MCP)."""
from __future__ import annotations

import asyncio
import logging
import json
import uuid
from typing import Any

import hashlib

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse

from app.auth.deps import can_approve, current_principal, login, require_admin
from app.config import settings
from app.db import budget, ledger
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


def _integrations() -> dict:
    s = settings()
    from app.integrations import gmail, sandbox, web
    return {"groq": bool(s.groq_api_key), "gemini": bool(s.gemini_api_key), "gmail": gmail.configured(),
            "gmail_sender": s.gmail_sender or None, "email_allow_list": len(s.allowed_recipients()),
            "tavily": web.configured(), "e2b": sandbox.configured(), "fred": bool(s.fred_api_key)}


@router.get("/ops/integrations")
async def ops_integrations(p: core.Principal = Depends(current_principal)):
    """Which outside services are switched on. Shows yes/no only, never a key."""
    return _integrations()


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
        msgs = _j(await c.fetch("SELECT direction, body, hedge, at, delivery, delivery_note, to_email, subject FROM vendor_messages WHERE package_id=$1 ORDER BY at", package_id))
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
    from app.jobs.approvals import decide_approval
    async with pool().acquire() as c:
        try:
            return await decide_approval(c, approval_id, p, decision, body.reason if body else None)
        except LookupError:
            raise HTTPException(404)
        except PermissionError as e:
            raise HTTPException(403, str(e))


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


# ------------------------------------------------------------------ uploads (bid / spec PDFs)
async def _read_pdf(f: UploadFile) -> bytes:
    limit = settings().max_upload_mb * 1024 * 1024
    data = await f.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(413, f"file is larger than {settings().max_upload_mb} MB")
    from app.skills.auditor.pdfextract import is_pdf
    if not is_pdf(data):
        raise HTTPException(415, "only PDF files are accepted")
    return data


async def _need_level(c, p: core.Principal, skill_id: str, level: int = 2) -> None:
    if await core.access_level(c, p, skill_id) < level:
        raise HTTPException(403, f"your role cannot do this ({skill_id} needs level {level})")


@router.post("/packages/{package_id}/bids", status_code=201)
async def upload_bid(package_id: uuid.UUID, file: UploadFile = File(...), vendor_name: str = Form(...),
                     vendor_email: str | None = Form(None), p: core.Principal = Depends(current_principal)):
    """Upload one vendor's bid PDF. Lines are read by format -> tables -> LLM, then matched to the package's item codes."""
    from app.llm.router import complete
    from app.skills.auditor.pdfextract import extract_lines
    data = await _read_pdf(file)
    async with pool().acquire() as c:
        await _need_level(c, p, "auditor.bid_leveling")
        pkg = await c.fetchrow("SELECT p.id, p.project_id, pr.org_id FROM packages p JOIN projects pr ON pr.id=p.project_id WHERE p.id=$1", package_id)
        if pkg is None:
            raise HTTPException(404, "package not found")
        reference = [{"code": r["item_code"], "description": r["description"]} for r in await c.fetch(
            "SELECT DISTINCT ON (item_code) item_code, description FROM bid_lines bl JOIN bids b ON b.id=bl.bid_id WHERE b.package_id=$1", package_id)]

        async def llm(task, messages, **kw):
            return await complete(task=task, messages=messages, conn=c, skill_id="upload.bid", **kw)
        lines, method = await extract_lines(data, reference=reference, llm=llm)
        if not lines:
            raise HTTPException(422, "could not find any priced lines in this PDF")
        try:
            await budget.ensure_room(c, len(data))
        except budget.StorageFull as e:
            raise HTTPException(507, str(e))
        async with c.transaction():
            vendor = await c.fetchrow("SELECT id, short FROM vendors WHERE org_id=$1 AND lower(name)=lower($2)", pkg["org_id"], vendor_name.strip())
            if vendor is None:
                used = {r["short"] for r in await c.fetch("SELECT short FROM vendors WHERE org_id=$1", pkg["org_id"])}
                short = next(ch for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if ch not in used)
                vendor = await c.fetchrow("INSERT INTO vendors (org_id, name, short, email) VALUES ($1,$2,$3,$4) RETURNING id, short",
                                          pkg["org_id"], vendor_name.strip(), short, vendor_email)
            if await c.fetchval("SELECT 1 FROM bids WHERE package_id=$1 AND vendor_id=$2", package_id, vendor["id"]):
                raise HTTPException(409, "this vendor already has a bid in this package")
            doc = await c.fetchval("INSERT INTO documents (project_id, kind, filename, sha256, content, pdf_meta) VALUES ($1,'bid',$2,$3,$4,$5) RETURNING id",
                                   pkg["project_id"], file.filename or "bid.pdf", hashlib.sha256(data).hexdigest(), data, {"read_by": method})
            total = sum((l["qty"] or 0) * l["unit_price"] for l in lines if l["unit_price"] is not None)
            bid = await c.fetchval("INSERT INTO bids (package_id, vendor_id, document_id, total) VALUES ($1,$2,$3,$4) RETURNING id",
                                   package_id, vendor["id"], doc, total)
            for i, l in enumerate(lines, start=1):
                await c.execute("""INSERT INTO bid_lines (bid_id, line_no, item_code, description, kind, qty, unit, unit_price, status, page)
                                   VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)""",
                                bid, i, l["code"], l["description"], l.get("kind", "equipment"), l["qty"] or 1, l["unit"] or "no",
                                l["unit_price"], "unmatched" if l.get("unmatched") else ("included" if l["unit_price"] is not None else "excluded"), l.get("page"))
            await ledger.append(c, actor_type=p.kind, actor_id=p.id, event_type="bid_uploaded", subject=str(bid),
                                payload={"vendor": vendor_name, "lines": len(lines), "read_by": method, "sha256": hashlib.sha256(data).hexdigest()})
        from app.agents.scheduler import trigger
        await trigger(c, "auditor", "bid_sweep", f"new bid from {vendor_name}")
    return {"bid_id": str(bid), "document_id": str(doc), "vendor_short": vendor["short"], "lines": len(lines), "read_by": method,
            "matched_codes": sum(1 for l in lines if not l.get("unmatched")),
            "unmatched": [l["description"] for l in lines if l.get("unmatched")][:10]}


@router.post("/projects/{project_id}/spec", status_code=201)
async def upload_spec(project_id: uuid.UUID, file: UploadFile = File(...), p: core.Principal = Depends(current_principal)):
    from app.skills.auditor.compliance import parse_clauses
    data = await _read_pdf(file)
    clauses = parse_clauses(data)
    if not clauses:
        raise HTTPException(422, "no numbered clauses (like 3.1, 3.2) found in this PDF")
    async with pool().acquire() as c:
        await _need_level(c, p, "auditor.compliance")
        if not await c.fetchval("SELECT 1 FROM projects WHERE id=$1", project_id):
            raise HTTPException(404, "project not found")
        try:
            await budget.ensure_room(c, len(data))
        except budget.StorageFull as e:
            raise HTTPException(507, str(e))
        doc = await c.fetchval("INSERT INTO documents (project_id, kind, filename, sha256, content) VALUES ($1,'spec',$2,$3,$4) RETURNING id",
                               project_id, file.filename or "spec.pdf", hashlib.sha256(data).hexdigest(), data)
        await ledger.append(c, actor_type=p.kind, actor_id=p.id, event_type="spec_uploaded", subject=str(doc), payload={"clauses": len(clauses)})
        from app.agents.scheduler import trigger
        await trigger(c, "auditor", "bid_sweep", f"new specification ({len(clauses)} clauses)")
    return {"document_id": str(doc), "clauses": len(clauses)}


# ------------------------------------------------------------------ what the agents found / made
@router.get("/packages/{package_id}/candidates")
async def candidates(package_id: uuid.UUID, p: core.Principal = Depends(current_principal)):
    async with pool().acquire() as c:
        return _j(await c.fetch("SELECT * FROM vendor_candidates WHERE package_id=$1 ORDER BY found_at DESC LIMIT 50", package_id))


@router.get("/vendor-messages")
async def vendor_messages(po_id: uuid.UUID | None = None, package_id: uuid.UUID | None = None, p: core.Principal = Depends(current_principal)):
    async with pool().acquire() as c:
        return _j(await c.fetch(
            """SELECT m.id, m.direction, m.subject, m.body, m.to_email, m.delivery, m.delivery_note, m.at, v.name vendor, v.short
               FROM vendor_messages m JOIN vendors v ON v.id=m.vendor_id
               WHERE ($1::uuid IS NULL OR m.po_id=$1) AND ($2::uuid IS NULL OR m.package_id=$2)
               ORDER BY m.at DESC LIMIT 100""", po_id, package_id))


@router.get("/artifacts")
async def artifacts(job_id: uuid.UUID | None = None, p: core.Principal = Depends(current_principal)):
    async with pool().acquire() as c:
        return _j(await c.fetch("""SELECT id, job_id, kind, name, mime, bytes, keep, created_at, expires_at FROM work_artifacts
                                   WHERE ($1::uuid IS NULL OR job_id=$1) ORDER BY created_at DESC LIMIT 50""", job_id))


@router.get("/artifacts/{artifact_id}")
async def artifact(artifact_id: uuid.UUID, p: core.Principal = Depends(current_principal)):
    async with pool().acquire() as c:
        r = await c.fetchrow("SELECT * FROM work_artifacts WHERE id=$1", artifact_id)
    if r is None:
        raise HTTPException(404, "artifact not found or already cleaned up")
    return _j([r])[0]


@router.post("/artifacts/{artifact_id}/keep")
async def artifact_keep(artifact_id: uuid.UUID, p: core.Principal = Depends(current_principal)):
    async with pool().acquire() as c:
        n = await c.execute("UPDATE work_artifacts SET keep=true WHERE id=$1", artifact_id)
    return {"kept": n.endswith("1")}


@router.get("/ops/storage")
async def ops_storage(p: core.Principal = Depends(current_principal)):
    async with pool().acquire() as c:
        used = await budget.db_size_mb(c)
        counts = {t: await c.fetchval(f"SELECT count(*) FROM {t}") for t in ("web_pages", "work_artifacts", "sandbox_runs", "vendor_candidates")}
    return {"used_mb": round(used, 1), "budget_mb": settings().storage_budget_mb, "rows": counts,
            "ttl_hours": {"web_pages": settings().web_ttl_hours, "artifacts": settings().artifact_ttl_hours}}


# ------------------------------------------------------------------ agents: schedules, wake-ups, run now
AGENT_ROLE = {"conductor": "Plans jobs and recovers after restarts", "auditor": "Checks bids and specs",
              "tracker": "Watches orders after award", "scout": "Finds vendors before bids", "herald": "Tells the right person",
              "receiver": "Checks deliveries on arrival"}


@router.get("/agents")
async def agents(p: core.Principal = Depends(current_principal)):
    async with pool().acquire() as c:
        sched = _j(await c.fetch("SELECT * FROM agent_schedules ORDER BY agent, task"))
        stats = {r["agent"]: dict(r) for r in await c.fetch(
            """SELECT agent, count(*) FILTER (WHERE at > now() - interval '1 day') wakeups_24h,
                      max(at) last_wakeup FROM agent_wakeups GROUP BY agent""")}
        working = {r["lane"]: r["n"] for r in await c.fetch(
            """SELECT split_part(s.skill_id, '.', 1) lane, count(*) n FROM job_steps s
               WHERE s.status IN ('ready','running') GROUP BY 1""")}
        skills = {r["agent"]: [r["n"], r["real"]] for r in await c.fetch(
            "SELECT agent, count(*) n, count(*) FILTER (WHERE status='real') real FROM skills GROUP BY agent")}
    out = []
    for a, role in AGENT_ROLE.items():
        st = stats.get(a, {})
        tasks = [x for x in sched if x["agent"] == a]
        n_sk, n_real = skills.get(a) or [0, 0]
        state = ("working" if working.get(a) else "idle" if any(x["enabled"] for x in tasks)
                 else "not_built" if n_sk and not n_real else "on_call" if not tasks else "off")
        out.append({"agent": a, "role": role, "tasks": tasks, "state": state,
                    "steps_running": working.get(a, 0), "wakeups_24h": st.get("wakeups_24h", 0),
                    "last_wakeup": st.get("last_wakeup").isoformat() if st.get("last_wakeup") else None,
                    "skills": (skills.get(a) or [0, 0])[0], "skills_real": (skills.get(a) or [0, 0])[1]})
    return out


@router.get("/agents/wakeups")
async def agent_wakeups(agent: str | None = None, limit: int = 40, p: core.Principal = Depends(current_principal)):
    async with pool().acquire() as c:
        return _j(await c.fetch("""SELECT * FROM agent_wakeups WHERE ($1::text IS NULL OR agent=$1) ORDER BY at DESC LIMIT $2""",
                                agent, min(limit, 200)))


@router.post("/agents/{agent}/{task}/run")
async def agent_run_now(agent: str, task: str, p: core.Principal = Depends(current_principal)):
    from app.agents.scheduler import TASKS, run_task
    if (agent, task) not in TASKS:
        raise HTTPException(404, "no such agent task")
    async with pool().acquire() as c:
        summary = await run_task(c, agent, task, "manual", f"asked by {p.name or p.id}")
    return {"summary": summary or "nothing to do"}


class ScheduleIn(BaseModel):
    enabled: bool | None = None
    every_minutes: int | None = None


@router.put("/agents/{agent}/{task}")
async def agent_schedule(agent: str, task: str, body: ScheduleIn, p: core.Principal = Depends(require_admin)):
    if body.every_minutes is not None and not 1 <= body.every_minutes <= 10080:
        raise HTTPException(422, "every_minutes must be 1..10080")
    async with pool().acquire() as c:
        n = await c.execute("""UPDATE agent_schedules SET enabled=coalesce($3, enabled), every_minutes=coalesce($4, every_minutes)
                               WHERE agent=$1 AND task=$2""", agent, task, body.enabled, body.every_minutes)
        await ledger.append(c, actor_type=p.kind, actor_id=p.id, event_type="agent_schedule_changed", subject=f"{agent}.{task}",
                            payload=body.model_dump(exclude_none=True))
    return {"updated": n.endswith("1")}


# ------------------------------------------------------------------ dashboard: KPIs, costs, board, activity, feed
EVENT_WORDS = {"approval_approved": "approved", "approval_rejected": "rejected", "message_sent": "email sent",
               "email_received": "vendor replied", "bid_uploaded": "bid uploaded", "spec_uploaded": "spec uploaded",
               "job_created": "job started", "lead_time_forecast": "arrival forecast"}


async def _latest_output(c, skill_id: str) -> dict:
    r = await c.fetchval("SELECT output FROM job_steps WHERE skill_id=$1 AND status='done' ORDER BY finished_at DESC NULLS LAST LIMIT 1", skill_id)
    return (r or {}).get("result", {}) if isinstance(r, dict) else {}


@router.get("/dashboard")
async def dashboard(p: core.Principal = Depends(current_principal)):
    s = settings()
    # Each query gets its own pooled connection and they run together: one round trip to Neon instead of ~25 in a row.
    async def q(kind: str, sql: str, *args):
        async with pool().acquire() as c:
            return await getattr(c, kind)(sql, *args)

    async def w(fn, *args):
        async with pool().acquire() as c:
            return await fn(c, *args)

    (hide_prices, pending, findings, at_risk, jobs7, wake24, lev, cart, comp, llm, by_provider_rows, sandbox, web, act,
     working_rows, needs_rows, done_rows, pkg, wk_rows, lg) = await asyncio.gather(
        w(_prices_hidden, p),
        q("fetchval", "SELECT count(*) FROM approvals WHERE status='pending'"),
        q("fetchval", "SELECT count(*) FROM findings WHERE status='open' AND needs_human"),
        q("fetchval", """SELECT count(*) FROM purchase_orders WHERE status='open'
                         AND (promised_date > need_by OR coalesce((state->>'p_late')::numeric, 0) > 0.5)"""),
        q("fetchrow", """SELECT count(*) total, count(*) FILTER (WHERE principal->>'kind' <> 'user') by_agents
                         FROM jobs WHERE created_at > now() - interval '7 days'"""),
        q("fetchval", "SELECT count(*) FROM agent_wakeups WHERE at > now() - interval '1 day'"),
        w(_latest_output, "auditor.bid_leveling"),
        w(_latest_output, "auditor.cartel_lens"),
        w(_latest_output, "auditor.compliance"),
        q("fetchrow", """SELECT count(*) calls, count(*) FILTER (WHERE cache_hit) cached, count(*) FILTER (WHERE error IS NOT NULL) errors,
                      coalesce(sum(tokens_in),0) tin, coalesce(sum(tokens_out),0) tout,
                      coalesce(sum(tokens_in) FILTER (WHERE model LIKE '%120b%'),0) tin120, coalesce(sum(tokens_out) FILTER (WHERE model LIKE '%120b%'),0) tout120,
                      coalesce(sum(tokens_in) FILTER (WHERE model LIKE '%20b%' AND model NOT LIKE '%120b%'),0) tin20,
                      coalesce(sum(tokens_out) FILTER (WHERE model LIKE '%20b%' AND model NOT LIKE '%120b%'),0) tout20
               FROM llm_calls WHERE at > date_trunc('day', now())"""),
        q("fetch", """SELECT provider, count(*) calls, coalesce(sum(tokens_in+tokens_out),0) tokens FROM llm_calls
                      WHERE at > now() - interval '7 days' GROUP BY provider ORDER BY 2 DESC"""),
        q("fetchrow", "SELECT count(*) runs, coalesce(sum(duration_ms),0) ms FROM sandbox_runs WHERE created_at > now() - interval '7 days'"),
        q("fetchval", "SELECT count(*) FROM web_pages"),
        # activity: steps per agent per hour, last 24 h
        q("fetch", """SELECT date_trunc('hour', started_at) h, lane, count(*) n FROM trace_spans
                      WHERE started_at > now() - interval '24 hours' AND lane IN ('auditor','tracker','scout','herald','receiver','conductor')
                      GROUP BY 1, 2 ORDER BY 1"""),
        # board
        q("fetch", """SELECT j.id, j.goal, j.status, j.principal->>'id' started_by,
                      (SELECT split_part(skill_id,'.',1) FROM job_steps WHERE job_id=j.id ORDER BY step_key LIMIT 1) agent,
                      (SELECT count(*) FROM job_steps WHERE job_id=j.id) steps, (SELECT count(*) FROM job_steps WHERE job_id=j.id AND status='done') done
               FROM jobs j WHERE j.status IN ('queued','running') ORDER BY j.created_at DESC LIMIT 6"""),
        q("fetch", """SELECT a.id, a.action, a.payload->>'to' "to", a.payload->>'text' text, a.amount_inr, a.created_at,
                      split_part(coalesce(f.skill_id,''),'.',1) agent, f.skill_id
               FROM approvals a LEFT JOIN findings f ON f.id=a.finding_id WHERE a.status='pending' ORDER BY a.created_at DESC LIMIT 10"""),
        q("fetch", """SELECT j.id, j.goal, j.status, j.principal->>'id' started_by, j.updated_at,
                      (SELECT split_part(skill_id,'.',1) FROM job_steps WHERE job_id=j.id ORDER BY step_key LIMIT 1) agent,
                      (SELECT count(*) FROM findings WHERE job_id=j.id) findings
               FROM jobs j WHERE j.status IN ('done','waiting_human','failed') AND j.updated_at > now() - interval '1 day'
               ORDER BY j.updated_at DESC LIMIT 12"""),
        q("fetchrow", "SELECT id, name FROM packages ORDER BY name LIMIT 1"),
        q("fetch", "SELECT 'wakeup' kind, agent, summary text, reason, at FROM agent_wakeups ORDER BY at DESC LIMIT 15"),
        q("fetch", """SELECT event_type, actor_type, actor_id, at FROM ledger_events
                      WHERE event_type = ANY($1::text[]) ORDER BY id DESC LIMIT 15""", list(EVENT_WORDS)),
    )
    by_provider, working, needs, done, wk = _j(by_provider_rows), _j(working_rows), _j(needs_rows), _j(done_rows), _j(wk_rows)
    hidden = [0.0, 0.0]
    for t in (lev.get("totals") or {}).values():
        lo, hi = (t.get("adjusted_range") or [t.get("quoted"), t.get("quoted")])
        hidden[0] += max(0, (lo or 0) - (t.get("quoted") or 0)); hidden[1] += max(0, (hi or 0) - (t.get("quoted") or 0))
    if_paid = (llm["tin120"] * s.price_in_120b + llm["tout120"] * s.price_out_120b + llm["tin20"] * s.price_in_20b + llm["tout20"] * s.price_out_20b) / 1e6
    funnel = []
    if pkg:
        bids, lines, asked, answered = await asyncio.gather(
            q("fetchval", "SELECT count(*) FROM bids WHERE package_id=$1", pkg["id"]),
            q("fetchval", "SELECT count(*) FROM bid_lines bl JOIN bids b ON b.id=bl.bid_id WHERE b.package_id=$1", pkg["id"]),
            q("fetchval", "SELECT count(*) FROM vendor_messages WHERE package_id=$1 AND direction='out'", pkg["id"]),
            q("fetchval", "SELECT count(*) FROM vendor_messages WHERE package_id=$1 AND direction='in'", pkg["id"]))
        funnel = [{"stage": "Bids", "n": bids}, {"stage": "Lines read", "n": lines},
                  {"stage": "Flags", "n": len(cart.get("flagged") or []) + len(comp.get("issues") or [])},
                  {"stage": "Asked", "n": asked}, {"stage": "Answered", "n": answered}]
    def who(r):
        aid = r["actor_id"] or ""
        if aid.startswith("agent:"):
            return aid.split(":", 1)[1]
        return {"user": "you", "api_key": "outside agent"}.get(r["actor_type"], "system")
    feed = wk + [{"kind": "event", "agent": who(r),
                  "text": EVENT_WORDS[r["event_type"]], "at": r["at"].isoformat()} for r in lg]
    feed.sort(key=lambda x: x["at"], reverse=True)
    hours: dict = {}
    for r in act:
        k = r["h"].isoformat()
        hours.setdefault(k, {"hour": k})[r["lane"]] = r["n"]
    return {
        "kpis": {"waiting_on_you": pending, "findings": findings, "orders_at_risk": at_risk,
                 "agent_started_pct": round(100 * jobs7["by_agents"] / jobs7["total"]) if jobs7["total"] else None,
                 "jobs_7d": jobs7["total"], "wakeups_24h": wake24,
                 "hidden_cost_inr": None if hide_prices else hidden, "cover_bid_pairs": len(cart.get("flagged") or []),
                 "clause_gaps": len(comp.get("issues") or [])},
        "cost": {"usd_actual": 0.0, "usd_if_paid": round(if_paid, 4), "llm_calls": llm["calls"], "cached": llm["cached"],
                 "errors": llm["errors"], "tokens": llm["tin"] + llm["tout"],
                 "groq_quota_pct": round(100 * (llm["tin120"] + llm["tout120"]) / s.groq_daily_token_quota, 1),
                 "by_provider": by_provider, "sandbox_runs": sandbox["runs"], "sandbox_seconds": round(sandbox["ms"] / 1000),
                 "web_pages_kept": web,
                 "prices": {"gpt-oss-120b": [s.price_in_120b, s.price_out_120b], "gpt-oss-20b": [s.price_in_20b, s.price_out_20b],
                            "source": "Groq pricing page, 1 Dec 2026"}},
        "activity": list(hours.values()),
        "board": {"working": working, "needs_you": needs, "done": done},
        "funnel": {"package": pkg["name"] if pkg else None, "package_id": str(pkg["id"]) if pkg else None, "stages": funnel},
        "feed": feed[:20],
    }


# ------------------------------------------------------------------ Telegram: link a chat, webhook
@router.post("/telegram/link-code")
async def telegram_link_code(p: core.Principal = Depends(current_principal)):
    from app.integrations import telegram
    if p.kind != "user":
        raise HTTPException(403, "only people can link Telegram")
    if not telegram.configured():
        return {"configured": False}
    async with pool().acquire() as c:
        code = await telegram.new_link_code(c, uuid.UUID(p.id))
        linked = await c.fetchval("SELECT count(*) FROM telegram_links WHERE user_id=$1", uuid.UUID(p.id))
    name = await telegram.bot_username()
    return {"configured": True, "code": code, "bot": name, "link": f"https://t.me/{name}?start={code}" if name else None,
            "linked_chats": linked}


@router.post("/telegram/webhook/{secret}")
async def telegram_webhook(secret: str, request: Request):
    import hmac
    from app.agents.telegram_bot import handle_update
    want = settings().telegram_webhook_secret
    if not want or not hmac.compare_digest(secret, want):
        raise HTTPException(404)
    async with pool().acquire() as c:
        await handle_update(c, await request.json())
    return {"ok": True}


@router.get("/skills/{skill_id}/latest")
async def skill_latest(skill_id: str, p: core.Principal = Depends(current_principal)):
    """The newest finished result of a skill (agents run these on a schedule, pages just read them)."""
    async with pool().acquire() as c:
        if await core.access_level(c, p, skill_id) < 1:
            raise HTTPException(403, "your role cannot view this")
        r = await c.fetchrow("""SELECT s.output, s.finished_at, s.job_id, j.principal->>'id' started_by FROM job_steps s JOIN jobs j ON j.id=s.job_id
                                WHERE s.skill_id=$1 AND s.status='done' ORDER BY s.finished_at DESC NULLS LAST LIMIT 1""", skill_id)
    if r is None:
        return {"output": None}
    return {"output": r["output"], "finished_at": r["finished_at"].isoformat() if r["finished_at"] else None,
            "job_id": str(r["job_id"]), "started_by": r["started_by"]}


@router.get("/me/access")
async def my_access(p: core.Principal = Depends(current_principal)):
    """Level per skill for the signed-in person, so the app can grey out what they may not use (0 off, 1 view, 2 run, 3 approve)."""
    async with pool().acquire() as c:
        ids = [r["id"] for r in await c.fetch("SELECT id FROM skills ORDER BY id")]
        return {"levels": {i: await core.access_level(c, p, i) for i in ids}, "role": p.name, "prices_hidden": await _prices_hidden(c, p)}


# ------------------------------------------------------------------ insights dashboard (filtered in the browser)
@router.get("/insights")
async def insights(package_id: uuid.UUID | None = None, p: core.Principal = Depends(current_principal)):
    """Rows for the interactive dashboard: every bid line, open orders with their arrival forecast, and what is waiting."""
    async with pool().acquire() as c:
        hide = await _prices_hidden(c, p)
        pkg = await c.fetchrow("SELECT id, name FROM packages WHERE ($1::uuid IS NULL OR id=$1) ORDER BY name LIMIT 1", package_id)
        lines = _j(await c.fetch(
            """SELECT v.short, v.name vendor, bl.item_code code, bl.description, bl.kind, bl.qty, bl.unit_price, bl.qty*bl.unit_price amount, bl.status
               FROM bid_lines bl JOIN bids b ON b.id=bl.bid_id JOIN vendors v ON v.id=b.vendor_id
               WHERE b.package_id=$1 AND bl.status <> 'unmatched' ORDER BY v.short, bl.line_no""", pkg["id"])) if pkg else []
        if hide:
            for l in lines:
                l["unit_price"] = l["amount"] = None
        lead = await _latest_output(c, "tracker.lead_time")
        cart = await _latest_output(c, "auditor.cartel_lens")
        comp = await _latest_output(c, "auditor.compliance")
        pending = _j(await c.fetch("""SELECT a.id, a.action, a.payload->>'to' "to", f.skill_id FROM approvals a LEFT JOIN findings f ON f.id=a.finding_id
                                     WHERE a.status='pending' ORDER BY a.created_at DESC LIMIT 5"""))
    return {"package": {"id": str(pkg["id"]), "name": pkg["name"]} if pkg else None, "prices_hidden": hide, "lines": lines,
            "orders": lead.get("orders") or [], "flagged_pairs": cart.get("flagged") or [],
            "spec_summary": comp.get("summary") or {}, "pending": pending}



# ------------------------------------------------------------------ linking records across systems
async def _org(c):
    return await c.fetchval("SELECT org_id FROM vendors LIMIT 1")


@router.get("/records/trail/{po_id}")
async def records_trail(po_id: uuid.UUID, p: core.Principal = Depends(current_principal)):
    from app.linking import engine as linking
    async with pool().acquire() as c:
        try:
            return await linking.trail(c, po_id)
        except ValueError as e:
            raise HTTPException(404, str(e))
        except Exception as e:  # noqa: BLE001  say what broke instead of a bare 500
            logging.getLogger("countercheck").exception("record trail failed for %s", po_id)
            raise HTTPException(500, f"record trail failed: {type(e).__name__}: {e}")


@router.get("/records/review")
async def records_review(p: core.Principal = Depends(current_principal)):
    from app.linking import engine as linking
    async with pool().acquire() as c:
        return await linking.review_queue(c, await _org(c))


@router.post("/records/links/{link_id}/{decision}")
async def records_decide(link_id: uuid.UUID, decision: str, p: core.Principal = Depends(current_principal)):
    from app.linking import engine as linking
    if decision not in ("confirm", "reject"):
        raise HTTPException(400, "confirm or reject")
    async with pool().acquire() as c:
        await _need_level(c, p, "records.link")
        row = await linking.set_status(c, await _org(c), link_id, "confirmed" if decision == "confirm" else "rejected")
        if row is None:
            raise HTTPException(404, "link not found")
        await ledger.append(c, actor_type=p.kind, actor_id=p.id, event_type=f"record_link_{decision}ed",
                            subject=str(link_id), payload={"po_id": str(row["id_a"]), "kind": row["kind_b"]})
        return {"ok": True, "status": row["status"]}


# ------------------------------------------------------------------ understand any document (diagram, JSON, data sheet, drawing, schedule)
DOC_EXT = (".mmd", ".mermaid", ".json", ".pdf", ".png", ".jpg", ".jpeg", ".csv", ".xlsx")


@router.post("/documents/understand", status_code=201)
async def understand_document(file: UploadFile = File(...), project_id: uuid.UUID | None = Form(None),
                              p: core.Principal = Depends(current_principal)):
    from app.docs.understand import understand
    from app.skills.scout.understand_doc import store_understanding
    limit = settings().max_upload_mb * 1024 * 1024
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(413, f"file is larger than {settings().max_upload_mb} MB")
    if not (file.filename or "").lower().endswith(DOC_EXT):
        raise HTTPException(415, "send a .mmd, .json, .pdf, .png, .jpg, .csv or .xlsx file")
    async with pool().acquire() as c:
        await _need_level(c, p, "docs.understand")
        try:
            await budget.ensure_room(c, len(data))
        except budget.StorageFull as e:
            raise HTTPException(507, str(e))
        pid = project_id or await c.fetchval("SELECT id FROM projects ORDER BY name LIMIT 1")
        res = await understand(c, data, file.filename, sandbox=True)
        doc_id = await c.fetchval("INSERT INTO documents (project_id, kind, filename, sha256, content) VALUES ($1,$2,$3,$4,$5) RETURNING id",
                                  pid, res["kind"], file.filename, hashlib.sha256(data).hexdigest(), data)
        aid = await store_understanding(c, res, f"understanding:{file.filename}")
        await ledger.append(c, actor_type=p.kind, actor_id=p.id, event_type="document_understood", subject=str(doc_id),
                            payload={"kind": res["kind"], "sha256": hashlib.sha256(data).hexdigest()})
    return {"document_id": str(doc_id), "artifact_id": aid, "project_id": str(pid), **res}


@router.post("/projects/{project_id}/schedule/import/{document_id}")
async def import_schedule(project_id: uuid.UUID, document_id: uuid.UUID, p: core.Principal = Depends(current_principal)):
    """Replace the project schedule with one read from a Mermaid gantt / CSV / XLSX. Keeps each activity's order link by code."""
    from app.docs.understand import understand
    async with pool().acquire() as c:
        await _need_level(c, p, "docs.understand", 3)
        d = await c.fetchrow("SELECT filename, content FROM documents WHERE id=$1 AND project_id=$2", document_id, project_id)
        if d is None:
            raise HTTPException(404, "document not found in this project")
        res = await understand(c, bytes(d["content"]), d["filename"], sandbox=False)
        rows = (res.get("structure") or {}).get("schedule_rows") or []
        cp = (res.get("structure") or {}).get("critical_path") or {}
        if not rows or not cp.get("ok"):
            raise HTTPException(422, "no valid schedule found in this document")
        async with c.transaction():
            keep = {r["code"]: r["po_id"] for r in await c.fetch("SELECT code, po_id FROM schedule_activities WHERE project_id=$1", project_id)}
            await c.execute("DELETE FROM schedule_activities WHERE project_id=$1", project_id)
            for r in rows:
                await c.execute("INSERT INTO schedule_activities (project_id, code, name, duration_days, depends_on, po_id) VALUES ($1,$2,$3,$4,$5,$6)",
                                project_id, r["code"], r["name"], r["duration_days"], r["depends_on"], keep.get(r["code"]))
            await ledger.append(c, actor_type=p.kind, actor_id=p.id, event_type="schedule_imported", subject=str(project_id),
                                payload={"activities": len(rows), "project_days": cp.get("end"), "document_id": str(document_id)})
    return {"activities": len(rows), "project_days": cp.get("end"), "critical_path": cp.get("critical_path")}



# ------------------------------------------------------------------ MCP page: servers, tools, API keys
class KeyIn(BaseModel):
    name: str


@router.get("/mcp/info")
async def mcp_info(request: Request, p: core.Principal = Depends(current_principal)):
    from app.mcp.servers import AGENTS as MCP_AGENTS, OWNER as MCP_OWNER
    base = (settings().public_base_url or str(request.base_url)).rstrip("/")
    tools: dict[str, list] = {a: [] for a in MCP_AGENTS}
    for m in core.REGISTRY.values():
        a = MCP_OWNER.get(m.agent, m.agent)
        tools[a if a in tools else "conductor"].append({"name": m.name, "skill": m.id, "description": m.description, "status": m.status})
    tools["conductor"] += [{"name": "run_job", "skill": None, "description": "Start a job from a template (check_bids, watch_orders).", "status": "real"},
                           {"name": "get_job", "skill": None, "description": "Status of a job and each finished step.", "status": "real"}]
    return {"base_url": base, "header": "x-api-key", "query_param": "key",
            "servers": [{"agent": a, "url": f"{base}/mcp/{a}/mcp", "tools": tools[a]} for a in MCP_AGENTS],
            "is_admin": await _is_admin(p)}


async def _is_admin(p: core.Principal) -> bool:
    if p.kind != "user":
        return False
    async with pool().acquire() as c:
        return bool(await c.fetchval("SELECT is_admin FROM users WHERE id=$1", uuid.UUID(p.id)))


@router.get("/api-keys")
async def list_api_keys(p: core.Principal = Depends(require_admin)):
    async with pool().acquire() as c:
        return _j(await c.fetch(
            """SELECT k.id, k.name, k.key_prefix, k.daily_quota, k.revoked, k.created_at,
                      coalesce((SELECT calls FROM api_key_usage u WHERE u.api_key_id=k.id AND u.day=current_date), 0) calls_today
               FROM api_keys k ORDER BY k.created_at DESC"""))


@router.post("/api-keys")
async def create_api_key(body: KeyIn, p: core.Principal = Depends(require_admin)):
    import secrets
    name = body.name.strip()[:80] or "MCP client"
    async with pool().acquire() as c:
        role = await c.fetchrow("SELECT id, org_id FROM roles WHERE name='Outside agent (MCP)'")
        if role is None:
            raise HTTPException(409, "the 'Outside agent (MCP)' role is missing: run python -m seed.load")
        raw = "cc_live_" + secrets.token_urlsafe(24)
        kid = await c.fetchval("""INSERT INTO api_keys (org_id, role_id, name, key_prefix, key_hash, daily_quota)
                                  VALUES ($1,$2,$3,$4,$5,500) RETURNING id""",
                               role["org_id"], role["id"], name, raw[:12], hashlib.sha256(raw.encode()).hexdigest())
        await ledger.append(c, actor_type=p.kind, actor_id=p.id, event_type="api_key_created", subject=str(kid), payload={"name": name})
    return {"id": str(kid), "name": name, "key": raw, "note": "Shown once. Store it somewhere safe."}


@router.post("/api-keys/{key_id}/revoke")
async def revoke_api_key(key_id: uuid.UUID, p: core.Principal = Depends(require_admin)):
    async with pool().acquire() as c:
        n = await c.execute("UPDATE api_keys SET revoked=true WHERE id=$1", key_id)
        await ledger.append(c, actor_type=p.kind, actor_id=p.id, event_type="api_key_revoked", subject=str(key_id))
    return {"revoked": n.endswith("1")}
