"""The skill harness: one decorator turns a function into a REST route, an MCP tool and a job step.

Every skill returns an Envelope. The harness (not the skill) enforces:
  - permission check (role_skill_access level >= 2 to run)
  - "no source, no claim" (claims without sources are dropped and counted)
  - low confidence -> needs_human
  - trace spans, findings and ledger events
"""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Literal

import asyncpg
from pydantic import BaseModel, Field

from app.db import ledger
from app.db.pool import pool
from app.jobs import bus

Label = Literal["measured", "simulated", "synthetic", "target", "demo", "sourced"]


class Source(BaseModel):
    kind: Literal["doc", "row", "url", "model", "email"]
    ref: str
    quote: str | None = None


class Envelope(BaseModel):
    result: Any = None
    sources: list[Source] = Field(default_factory=list)
    confidence: float = 0.0
    needs_human: bool = False
    reason: str | None = None
    meta: dict[str, Any] = Field(default_factory=dict)


@dataclass
class Principal:
    kind: Literal["user", "api_key", "system"]
    id: str
    role_id: str | None
    name: str = ""

    def as_json(self) -> dict:
        return {"kind": self.kind, "id": self.id, "role_id": self.role_id, "name": self.name}


SYSTEM = Principal("system", "system", None, "system")


@dataclass
class Manifest:
    id: str                      # agent.name
    agent: str
    name: str
    description: str
    fn: Callable[..., Awaitable[Envelope]]
    input_model: type[BaseModel]
    irreversible: bool = False
    handoff_below: float = 0.6
    status: Literal["real", "stub"] = "real"
    label: Label = "demo"


REGISTRY: dict[str, Manifest] = {}


def skill(*, id: str, description: str, input: type[BaseModel], irreversible: bool = False,
          handoff_below: float = 0.6, status: str = "real", label: Label = "demo"):
    agent, name = id.split(".", 1)

    def deco(fn):
        REGISTRY[id] = Manifest(id, agent, name, description, fn, input, irreversible, handoff_below, status, label)
        return fn
    return deco


# ---------------------------------------------------------------- tracing
class Tracer:
    """Writes trace_spans rows and publishes them on the in-process bus for the Anatomy page."""

    def __init__(self, conn: asyncpg.Connection, job_id=None, step_id=None):
        self.conn, self.job_id, self.step_id = conn, job_id, step_id
        self._stack: list[uuid.UUID] = []

    @asynccontextmanager
    async def span(self, lane: str, name: str, **attrs):
        sid = uuid.uuid4()
        parent = self._stack[-1] if self._stack else None
        started = datetime.now(timezone.utc)
        holder: dict[str, Any] = {"decision": None, "attrs": dict(attrs), "status": "ok"}
        self._stack.append(sid)
        await bus.publish(self.job_id, {"type": "span_start", "span_id": str(sid), "parent": str(parent) if parent else None,
                                        "lane": lane, "name": name, "at": started.isoformat()})
        try:
            yield holder
        except Exception as e:
            holder["status"] = "error"; holder["attrs"]["error"] = str(e)[:300]
            raise
        finally:
            self._stack.pop()
            ended = datetime.now(timezone.utc)
            await self.conn.execute(
                """INSERT INTO trace_spans (span_id, parent_span_id, job_id, step_id, lane, name, started_at, ended_at, status, decision, attrs)
                   VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)""",
                sid, parent, self.job_id, self.step_id, lane, name, started, ended, holder["status"],
                holder["decision"], json.loads(json.dumps(holder["attrs"], default=str)))
            await bus.publish(self.job_id, {"type": "span_end", "span_id": str(sid), "lane": lane, "name": name,
                                            "status": holder["status"], "decision": holder["decision"],
                                            "ms": int((ended - started).total_seconds() * 1000)})


@dataclass
class SkillContext:
    conn: asyncpg.Connection
    principal: Principal
    tracer: Tracer
    job_id: Any = None
    step_id: Any = None
    idempotency_key: str | None = None
    extra: dict = field(default_factory=dict)

    async def llm(self, task: str, messages: list[dict], **kw) -> dict:
        from app.llm.router import complete
        async with self.tracer.span("llm", f"llm.{task}") as sp:
            res = await complete(task=task, messages=messages, conn=self.conn, job_id=self.job_id,
                                 step_id=self.step_id, **kw)
            sp["attrs"].update({k: res[k] for k in ("provider", "model", "tokens_in", "tokens_out", "cache_hit", "replay")})
            return res


# ---------------------------------------------------------------- permissions
class Forbidden(Exception):
    pass


async def access_level(conn: asyncpg.Connection, principal: Principal, skill_id: str) -> int:
    if principal.kind == "system":
        return 3
    if not principal.role_id:
        return 0
    lvl = await conn.fetchval("SELECT level FROM role_skill_access WHERE role_id=$1 AND skill_id=$2",
                              uuid.UUID(principal.role_id), skill_id)
    return int(lvl or 0)


def idempotency_key(job_id, step_key: str, skill_id: str, payload: dict) -> str:
    raw = f"{job_id}|{step_key}|{skill_id}|{json.dumps(payload, sort_keys=True, default=str)}"
    return hashlib.sha256(raw.encode()).hexdigest()


# ---------------------------------------------------------------- run
async def run(skill_id: str, payload: dict, principal: Principal, *, job_id=None, step_id=None,
              idem: str | None = None, conn: asyncpg.Connection | None = None) -> Envelope:
    m = REGISTRY.get(skill_id)
    if m is None:
        raise KeyError(f"unknown skill {skill_id}")
    inp = m.input_model.model_validate(payload)

    async def _go(c: asyncpg.Connection) -> Envelope:
        if await access_level(c, principal, skill_id) < 2:
            raise Forbidden(f"{principal.kind}:{principal.name or principal.id} may not run {skill_id}")
        tracer = Tracer(c, job_id, step_id)
        ctx = SkillContext(c, principal, tracer, job_id, step_id, idem)
        t0 = time.perf_counter()
        async with tracer.span(m.agent, m.id, input=inp.model_dump(mode="json")) as sp:
            env: Envelope = await m.fn(ctx, inp)
            sp["decision"] = env.meta.get("decision")
            sp["attrs"]["confidence"] = env.confidence
        # harness rules
        blocked = 0
        if isinstance(env.result, dict) and "claims" in env.result:
            kept = [cl for cl in env.result["claims"] if cl.get("sources")]
            blocked = len(env.result["claims"]) - len(kept)
            env.result["claims"] = kept
        if env.confidence < m.handoff_below and not env.needs_human:
            env.needs_human = True
            env.reason = env.reason or f"confidence {env.confidence:.2f} is below {m.handoff_below}"
        env.meta.update({"skill": m.id, "skill_status": m.status, "label": env.meta.get("label", m.label),
                         "claims_blocked": blocked, "latency_ms": int((time.perf_counter() - t0) * 1000),
                         "job_id": str(job_id) if job_id else None, "step_id": str(step_id) if step_id else None})
        await ledger.append(c, actor_type=principal.kind, actor_id=principal.id, event_type="skill_run",
                            subject=m.id, payload={"needs_human": env.needs_human, "confidence": env.confidence,
                                                   "job_id": str(job_id) if job_id else None})
        return env

    if conn is not None:
        return await _go(conn)
    async with pool().acquire() as c:
        return await _go(c)
