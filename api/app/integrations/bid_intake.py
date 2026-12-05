"""One way in for a vendor's bid PDF, used by the upload button and by the email inbox.
Reads the lines (format -> tables -> LLM -> Gemini vision), stores the bid, writes the ledger and wakes the Auditor."""
from __future__ import annotations

import hashlib
import uuid

from app.db import budget, ledger


class IntakeError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


async def ingest_bid(c, package_id: uuid.UUID, data: bytes, filename: str, vendor_name: str, vendor_email: str | None, *,
                     actor_type: str, actor_id: str, source: str = "upload") -> dict:
    from app.llm.router import complete
    from app.skills.auditor.pdfextract import extract_lines
    pkg = await c.fetchrow("SELECT p.id, p.name, p.project_id, pr.org_id FROM packages p JOIN projects pr ON pr.id=p.project_id WHERE p.id=$1", package_id)
    if pkg is None:
        raise IntakeError(404, "package not found")
    reference = [{"code": r["item_code"], "description": r["description"]} for r in await c.fetch(
        "SELECT DISTINCT ON (item_code) item_code, description FROM bid_lines bl JOIN bids b ON b.id=bl.bid_id WHERE b.package_id=$1", package_id)]

    async def llm(task, messages, **kw):
        return await complete(task=task, messages=messages, conn=c, skill_id="upload.bid", **kw)
    lines, method = await extract_lines(data, reference=reference, llm=llm)
    if not lines:
        raise IntakeError(422, "could not find any priced lines in this PDF")
    try:
        await budget.ensure_room(c, len(data))
    except budget.StorageFull as e:
        raise IntakeError(507, str(e))
    sha = hashlib.sha256(data).hexdigest()
    async with c.transaction():
        vendor = await c.fetchrow("SELECT id, short FROM vendors WHERE org_id=$1 AND lower(name)=lower($2)", pkg["org_id"], vendor_name.strip())
        if vendor is None:
            used = {r["short"] for r in await c.fetch("SELECT short FROM vendors WHERE org_id=$1", pkg["org_id"])}
            short = next(ch for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if ch not in used)
            vendor = await c.fetchrow("INSERT INTO vendors (org_id, name, short, email) VALUES ($1,$2,$3,$4) RETURNING id, short",
                                      pkg["org_id"], vendor_name.strip(), short, vendor_email)
        if await c.fetchval("SELECT 1 FROM bids WHERE package_id=$1 AND vendor_id=$2", package_id, vendor["id"]):
            raise IntakeError(409, "this vendor already has a bid in this package")
        doc = await c.fetchval("INSERT INTO documents (project_id, kind, filename, sha256, content, pdf_meta) VALUES ($1,'bid',$2,$3,$4,$5) RETURNING id",
                               pkg["project_id"], filename or "bid.pdf", sha, data, {"read_by": method, "source": source})
        total = sum((l["qty"] or 0) * l["unit_price"] for l in lines if l["unit_price"] is not None)
        bid = await c.fetchval("INSERT INTO bids (package_id, vendor_id, document_id, total) VALUES ($1,$2,$3,$4) RETURNING id",
                               package_id, vendor["id"], doc, total)
        for i, l in enumerate(lines, start=1):
            await c.execute("""INSERT INTO bid_lines (bid_id, line_no, item_code, description, kind, qty, unit, unit_price, status, page)
                               VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)""",
                            bid, i, l["code"], l["description"], l.get("kind", "equipment"), l["qty"] or 1, l["unit"] or "no",
                            l["unit_price"], "unmatched" if l.get("unmatched") else ("included" if l["unit_price"] is not None else "excluded"), l.get("page"))
        await ledger.append(c, actor_type=actor_type, actor_id=actor_id, event_type="bid_uploaded", subject=str(bid),
                            payload={"vendor": vendor_name, "lines": len(lines), "read_by": method, "sha256": sha, "source": source})
    from app.agents.scheduler import trigger
    await trigger(c, "auditor", "bid_sweep", f"new bid from {vendor_name}" + (" (by email)" if source == "email" else ""))
    return {"bid_id": str(bid), "document_id": str(doc), "vendor_short": vendor["short"], "lines": len(lines), "read_by": method,
            "package": pkg["name"], "matched_codes": sum(1 for l in lines if not l.get("unmatched")),
            "unmatched": [l["description"] for l in lines if l.get("unmatched")][:10]}
