"""docs.understand: read a stored document beyond OCR (Mermaid, JSON, data sheet, drawing, diagram image, schedule)."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone

from pydantic import BaseModel, Field

from app.config import settings
from app.db.budget import StorageFull, ensure_room
from app.docs.understand import understand
from app.harness.core import Envelope, SkillContext, Source, skill


class DocIn(BaseModel):
    document_id: str = Field(description="Document id (uuid) of an uploaded file")


async def store_understanding(conn, result: dict, name: str, *, job_id=None, step_id=None) -> str:
    """Save the result as a work_artifact (kind doc_understanding) that expires after the artifact TTL."""
    payload = json.loads(json.dumps(result, default=str))
    size = len(json.dumps(payload))
    await ensure_room(conn, size)
    expires = datetime.now(timezone.utc) + timedelta(hours=settings().artifact_ttl_hours)
    aid = await conn.fetchval(
        """INSERT INTO work_artifacts (job_id, step_id, kind, name, mime, content, bytes, expires_at)
           VALUES ($1,$2,'doc_understanding',$3,'application/json',$4,$5,$6) RETURNING id""",
        _u(job_id), _u(step_id), name, payload, size, expires)
    return str(aid)


def _u(v):
    return None if v is None else v if isinstance(v, uuid.UUID) else uuid.UUID(str(v))


@skill(id="docs.understand", input=DocIn, label="demo", handoff_below=0.5,
       description="Understand an uploaded document beyond OCR: Mermaid diagrams (nodes, edges, cycles, gantt critical path), "
                   "JSON and BOQ line items with arithmetic checks, data sheets (normalised specs), drawings (title block, "
                   "equipment tags), diagram images (via vision, unverified) and schedule CSV/XLSX.")
async def understand_doc(ctx: SkillContext, inp: DocIn) -> Envelope:
    row = await ctx.conn.fetchrow("SELECT id, filename, content FROM documents WHERE id=$1", uuid.UUID(inp.document_id))
    if row is None:
        return Envelope(result={"found": False}, confidence=0.0, needs_human=True, reason="document not found", meta={"label": "demo"})
    async with ctx.tracer.span("scout", "understand_document") as sp:
        res = await understand(ctx.conn, bytes(row["content"]), row["filename"], llm=ctx.llm)
        sp["decision"] = {"question": f"What is {row['filename']}?", "chosen": res["kind"], "how": res["how"]}
        sp["attrs"]["warnings"] = len(res["warnings"])
    artifact_id, reason = None, None
    try:
        artifact_id = await store_understanding(ctx.conn, res, f"understanding:{row['filename']}", job_id=ctx.job_id, step_id=ctx.step_id)
    except StorageFull as e:
        reason = str(e)
    ref = f"documents:{row['id']}"
    src = Source(kind="doc", ref=ref, quote=res["summary"][:200])
    out = {**res, "document_id": str(row["id"]), "artifact_id": artifact_id,
           "claims": [{"text": res["summary"], "sources": [src.model_dump()]}]}
    unverified = res["kind"] == "image"
    conf = 0.3 if res["kind"] in ("text", "binary") else 0.5 if unverified else 0.85
    return Envelope(result=out, sources=[src], confidence=conf,
                    needs_human=bool(res["warnings"]) and (unverified or res["kind"] == "text") or reason is not None,
                    reason=reason or (res["warnings"][0] if res["warnings"] and (unverified or res["kind"] == "text") else None),
                    meta={"label": "demo", "decision": {"kind": res["kind"], "how": res["how"]}})
