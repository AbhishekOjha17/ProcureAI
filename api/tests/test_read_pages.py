"""scout.read_pages: PDF -> page images (sandbox, faked locally) -> Gemini per page (faked) -> one answer.
The DB tests skip without DATABASE_URL."""
import hashlib
import io
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import pytest
import pytest_asyncio
from pypdf import PdfWriter

from app.config import settings
from app.docs import vision
from app.integrations import sandbox
from app.skills.scout import read_pages as rp   # registers the skill

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="DATABASE_URL not set")


def pdf(pages: int) -> bytes:
    w = PdfWriter()
    for _ in range(pages):
        w.add_blank_page(width=595, height=842)
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


async def local_backend(code, files, timeout_s):
    """The sandbox script, run with this Python (it has pypdfium2, so the pdfium path is used)."""
    with tempfile.TemporaryDirectory() as d:
        inp, out = Path(d, "input"), Path(d, "output")
        inp.mkdir(); out.mkdir()
        for n, b in files.items():
            (inp / n).write_bytes(b)
        code = code.replace("/home/user/input", str(inp)).replace("/home/user/output", str(out))
        p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=timeout_s)
        return {"stdout": p.stdout, "stderr": p.stderr, "exit_code": p.returncode,
                "files": {f.name: f.read_bytes() for f in out.iterdir()}}


def test_server_render_respects_the_page_cap():
    pages, log = rp.render_on_server(pdf(3), 2)
    assert len(pages) == 2 and all(p[:4] == b"\x89PNG" for p in pages)
    assert log[-1].startswith("page 2 of 2")
    with pytest.raises(Exception):
        rp.PagesIn(document_id="x", max_pages=rp.HARD_CAP + 1)


@pytest_asyncio.fixture
async def db():
    from app.db import pool as poolmod
    poolmod._pool = None
    await poolmod.open_pool()
    from seed import load
    await load.main()
    async with poolmod.pool().acquire() as c:
        yield c
    await poolmod.pool().close()
    poolmod._pool = None


async def _doc(c, data: bytes) -> str:
    proj = await c.fetchval("SELECT id FROM projects LIMIT 1")
    return str(await c.fetchval("INSERT INTO documents (project_id, kind, filename, sha256, content) VALUES ($1,'other','scan.pdf',$2,$3) RETURNING id",
                                proj, hashlib.sha256(data).hexdigest(), data))


async def _run(c, payload):
    from app.harness.core import SYSTEM, run
    return await run("scout.read_pages", payload, SYSTEM, conn=c)


@needs_db
@pytest.mark.asyncio
async def test_each_page_is_read_and_cited(db, monkeypatch):
    monkeypatch.setattr(sandbox, "_backend", local_backend)
    monkeypatch.setattr(settings(), "gemini_api_key", "k")
    monkeypatch.setattr(settings(), "groq_api_key", "")            # merge falls back to the page notes
    seen = []

    async def fake_page(png, q):
        seen.append(png[:4])
        return {"text": f"Page {len(seen)} shows a busduct drawing", "facts": [f"rating 2500 A (sheet {len(seen)})"], "provider": "gemini", "error": None}
    monkeypatch.setattr(vision, "page_read", fake_page)
    t0 = datetime.now(timezone.utc)
    env = await _run(db, {"document_id": await _doc(db, pdf(3)), "max_pages": 3})
    r = env.result
    assert r["rendered_in"] == "E2B sandbox" and len(r["pages"]) == 3 and seen == [b"\x89PNG"] * 3
    assert "(p.1)" in r["answer"] and "(p.3)" in r["answer"]
    assert any("page 3 of 3 rendered" in l for l in r["sandbox_log"])
    assert [s.ref.endswith(f"#page={i}") for i, s in enumerate(env.sources, 1)] == [True] * 3
    names = [x["name"] for x in await db.fetch("SELECT name FROM trace_spans WHERE lane='scout' AND name <> 'scout.read_pages' AND started_at >= $1 ORDER BY started_at", t0)]
    assert names == ["split into pages", "page 1", "page 2", "page 3"]


@needs_db
@pytest.mark.asyncio
async def test_sandbox_off_renders_on_our_server_and_caps_pages(db, monkeypatch):
    monkeypatch.setattr(settings(), "e2b_api_key", "")
    monkeypatch.setattr(settings(), "gemini_api_key", "k")
    monkeypatch.setattr(settings(), "groq_api_key", "")

    async def fake_page(png, q):
        return {"text": "blank page", "facts": [], "provider": "gemini", "error": None}
    monkeypatch.setattr(vision, "page_read", fake_page)
    env = await _run(db, {"document_id": await _doc(db, pdf(4)), "max_pages": 2})
    assert env.result["rendered_in"] == "our server, sandbox off" and len(env.result["pages"]) == 2


@needs_db
@pytest.mark.asyncio
async def test_no_gemini_means_no_answer(db, monkeypatch):
    monkeypatch.setattr(settings(), "gemini_api_key", "")
    env = await _run(db, {"document_id": await _doc(db, pdf(2))})
    assert env.needs_human and env.result["answer"] is None and "Gemini" in env.reason
