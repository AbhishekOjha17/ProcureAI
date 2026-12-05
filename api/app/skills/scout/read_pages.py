"""scout.read_pages: split a PDF into page images in the E2B sandbox, read each page with Gemini vision,
then merge the page notes into one answer with page citations.

Every page is its own traced span ("page 3"), written as soon as that page is read, so Anatomy and the
web page show pages ticking off live. If E2B is off, pages are rendered on our server (pypdfium2, which
comes with pdfplumber) and the result says so. If Gemini is off, nothing is invented: a person is asked.
"""
from __future__ import annotations

import asyncio
import base64
import io
import re
import uuid

from pydantic import BaseModel, Field

from app.docs import vision
from app.harness.core import Envelope, SkillContext, Source, skill
from app.integrations import sandbox

HARD_CAP = 12            # Gemini free tier is about 10 requests a minute
SPACE_AFTER = 8          # above this many pages, wait between Gemini calls
SPACING_S = 6.0
MAX_PNG = 280 * 1024     # the sandbox hands back PNGs up to 300 KB each
DEFAULT_Q = "Summarise what each page shows and list every number, item, date and party"

# Runs inside the sandbox (no internet). Tries the renderers the image may have; prints one line per page.
SANDBOX_SCRIPT = r'''
import os, io
src = "/home/user/input/doc.pdf"; out = "/home/user/output"
MAXP = {max_pages}; LIMIT = {limit}
def save(i, png):
    open(f"{{out}}/page_{{i:02d}}.png", "wb").write(png)
done = 0
try:
    import fitz
    doc = fitz.open(src); n = len(doc); print(f"renderer: PyMuPDF, {{n}} pages")
    for i in range(min(n, MAXP)):
        for dpi in (110, 90, 72, 60):
            png = doc[i].get_pixmap(dpi=dpi, colorspace=fitz.csGRAY).tobytes("png")
            if len(png) <= LIMIT: break
        save(i + 1, png); done += 1; print(f"page {{i + 1}} of {{min(n, MAXP)}} rendered ({{dpi}} dpi, {{len(png) // 1024}} KB)")
except ImportError:
    try:
        import pypdfium2 as pdfium
        doc = pdfium.PdfDocument(src); n = len(doc); print(f"renderer: pdfium, {{n}} pages")
        for i in range(min(n, MAXP)):
            for scale in (110 / 72, 90 / 72, 1.0, 60 / 72):
                im = doc[i].render(scale=scale).to_pil().convert("L"); b = io.BytesIO(); im.save(b, "PNG", optimize=True); png = b.getvalue()
                if len(png) <= LIMIT: break
            save(i + 1, png); done += 1; print(f"page {{i + 1}} of {{min(n, MAXP)}} rendered ({{len(png) // 1024}} KB)")
    except ImportError:
        print("no PDF renderer in this sandbox image")
print(f"rendered {{done}} page(s)")
'''


class PagesIn(BaseModel):
    document_id: str = Field(description="Document id (uuid) of an uploaded PDF")
    question: str = Field(default=DEFAULT_Q, description="What to look for on every page")
    max_pages: int = Field(default=8, ge=1, le=HARD_CAP, description=f"Pages to read (at most {HARD_CAP}: Gemini free tier)")


def render_on_server(data: bytes, max_pages: int) -> tuple[list[bytes], list[str]]:
    """Fallback when the sandbox is off or has no renderer: pypdfium2 (installed with pdfplumber)."""
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(data)
    n = min(len(doc), max_pages)
    pages, log = [], [f"renderer: pdfium on our server, {len(doc)} pages"]
    for i in range(n):
        for scale in (110 / 72, 90 / 72, 1.0, 60 / 72):
            im = doc[i].render(scale=scale).to_pil().convert("L")
            b = io.BytesIO()
            im.save(b, "PNG", optimize=True)
            png = b.getvalue()
            if len(png) <= MAX_PNG:
                break
        pages.append(png)
        log.append(f"page {i + 1} of {n} rendered ({len(png) // 1024} KB)")
    return pages, log


async def render_pages(ctx: SkillContext, data: bytes, max_pages: int) -> tuple[list[bytes], list[str], str]:
    """Returns (png pages, log lines, where). Sandbox first; our server if it is off or cannot render."""
    if sandbox.configured() or sandbox._backend is not sandbox._e2b_backend:
        code = SANDBOX_SCRIPT.format(max_pages=max_pages, limit=MAX_PNG)
        res = await sandbox.run_python(code, files={"doc.pdf": data}, timeout_s=90, conn=ctx.conn,
                                       job_id=ctx.job_id, step_id=ctx.step_id, skill_id="scout.read_pages")
        log = [l for l in (res.get("stdout") or "").splitlines() if l.strip()]
        outs = res.get("outputs") or {}
        names = sorted(k for k in outs if re.fullmatch(r"page_\d+\.png", k) and isinstance(outs[k], dict))
        pages = [base64.b64decode(outs[k]["png_base64"]) for k in names]
        if pages:
            return pages, log, "E2B sandbox"
        log.append("sandbox could not render the pages: " + ((res.get("stderr") or "no renderer").strip().splitlines() or [""])[-1][:160])
        pages, more = render_on_server(data, max_pages)
        return pages, log + more, "our server (the sandbox could not render)"
    pages, log = render_on_server(data, max_pages)
    return pages, ["sandbox off (no E2B key)"] + log, "our server, sandbox off"


def _notes(pages: list[dict]) -> str:
    return "\n".join(f"(p.{p['page']}) {p['text']}" + (f" Facts: {'; '.join(p['facts'][:12])}" if p["facts"] else "") for p in pages)


@skill(id="scout.read_pages", input=PagesIn, label="demo", handoff_below=0.5,
       description="Read a PDF page by page: split it into page images in the E2B sandbox, read each page with Gemini vision, "
                   "then merge the notes into one answer with page citations. Works for scans and drawings that have no text layer.")
async def read_pages(ctx: SkillContext, inp: PagesIn) -> Envelope:
    row = await ctx.conn.fetchrow("SELECT id, filename, content FROM documents WHERE id=$1", uuid.UUID(inp.document_id))
    if row is None:
        return Envelope(result={"found": False}, confidence=0.0, needs_human=True, reason="document not found", meta={"label": "demo"})
    data = bytes(row["content"])
    if not data.startswith(b"%PDF"):
        return Envelope(result={"found": True, "pdf": False}, confidence=0.0, needs_human=True,
                        reason=f"{row['filename']} is not a PDF", meta={"label": "demo"})
    if not vision.configured():
        return Envelope(result={"found": True, "pages": [], "answer": None}, confidence=0.0, needs_human=True,
                        reason="Gemini vision is off (no GEMINI_API_KEY): no page was read, so there is no answer.",
                        meta={"label": "demo"})
    max_pages = min(inp.max_pages, HARD_CAP)
    async with ctx.tracer.span("scout", "split into pages") as sp:
        pngs, log, where = await render_pages(ctx, data, max_pages)
        sp["decision"] = {"question": f"How many pages of {row['filename']} to read?", "chosen": f"{len(pngs)} page(s)", "where": where}
        sp["attrs"].update({"rendered_in": where, "pages": len(pngs)})
    if not pngs:
        return Envelope(result={"found": True, "pages": [], "answer": None, "sandbox_log": log, "rendered_in": where},
                        confidence=0.0, needs_human=True, reason="no page could be rendered", meta={"label": "demo"})

    pages = []
    for i, png in enumerate(pngs, start=1):
        if i > 1 and len(pngs) > SPACE_AFTER:
            await asyncio.sleep(SPACING_S)          # stay under the free-tier rate limit
        async with ctx.tracer.span("scout", f"page {i}", page=i, kb=len(png) // 1024) as sp:
            r = await vision.page_read(png, inp.question)
            note = {"page": i, "text": r.get("text") or "", "facts": r.get("facts") or [], "error": r.get("error")}
            pages.append(note)
            sp["decision"] = {"question": f"What is on page {i}?", "chosen": (note["text"] or note["error"] or "")[:160],
                              "facts": len(note["facts"])}
            if note["error"]:
                sp["status"] = "error"
        log.append(f"page {i} read" + (f" (error: {note['error']})" if note["error"] else f": {len(note['facts'])} fact(s)"))

    read = [p for p in pages if not p["error"]]
    fallback = _notes(read) or "No page could be read."
    answer, provider = fallback, None
    if read:
        res = await ctx.llm("merge_pages", [
            {"role": "system", "content": "You merge page-by-page notes of one document into one clear answer for a procurement team. "
                                          "Answer the question. Cite every fact with its page like (p.3). Use only the notes. Under 220 words."},
            {"role": "user", "content": f"Question: {inp.question}\n\nNotes:\n{_notes(read)}"}], fallback=fallback, max_tokens=700)
        answer, provider = res["text"], res.get("provider")

    srcs = [Source(kind="doc", ref=f"document:{row['id']}#page={p['page']}", quote=p["text"][:160]) for p in read]
    conf = round(0.75 * len(read) / len(pages), 2)
    return Envelope(
        result={"document_id": str(row["id"]), "filename": row["filename"], "question": inp.question, "pages": pages,
                "answer": answer, "merged_by": provider, "rendered_in": where, "sandbox_log": log,
                "read_with": "gemini vision (unverified: check the pages before you rely on a number)"},
        sources=srcs, confidence=conf, needs_human=len(read) < len(pages),
        reason=None if len(read) == len(pages) else f"{len(pages) - len(read)} page(s) could not be read",
        meta={"label": "demo", "decision": {"pages": len(pages), "read": len(read), "rendered_in": where}})
