"""Document understanding: Mermaid, JSON/BOQ, data sheet, drawing, schedule CSV, vision (mocked), sandbox (mocked)."""
import hashlib
import json
import os
import sys
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

from app.config import settings
from app.docs import mermaid, vision
from app.docs.understand import detect_kind, understand
from app.integrations import sandbox

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="DATABASE_URL not set")


@pytest.fixture(scope="module")
def kit(tmp_path_factory):
    """Build the sample files once into a temp folder."""
    from seed import make_doc_kit
    out = tmp_path_factory.mktemp("kit")
    make_doc_kit.OUT = out
    make_doc_kit.main()
    return out


async def run(kit, name, **kw):
    return await understand(None, (kit / name).read_bytes(), name, sandbox=False, **kw)


# ------------------------------------------------------------------ mermaid
def test_flowchart_nodes_edges_labels():
    p = mermaid.parse('flowchart TD\n  A[Transformer] -->|11kV| B["Main panel (ACB 4000A)"]\n'
                      '  B --> C(Busduct) & D{Sub}\n  subgraph SP [Sub panels]\n    C\n  end\n  B -- feeder --> E\n')
    ids = {n["id"]: n for n in p["nodes"]}
    assert ids["B"]["label"] == "Main panel (ACB 4000A)" and ids["D"]["shape"] == "decision"
    pairs = {(e["src"], e["dst"]): e["label"] for e in p["edges"]}
    assert pairs[("A", "B")] == "11kV" and ("B", "C") in pairs and ("B", "D") in pairs and pairs[("B", "E")] == "feeder"
    assert p["subgraphs"][0]["title"] == "Sub panels" and ids["C"]["subgraph"] == "SP"
    chk = {c["name"]: c for c in p["checks"]}
    assert chk["cycles"]["ok"] and chk["start_nodes"]["detail"] == ["A"] and "B" in chk["longest_path"]["detail"]


def test_cycle_and_unreachable():
    p = mermaid.parse("graph LR\n  S --> A\n  A --> B\n  B --> A\n  X\n")
    chk = {c["name"]: c for c in p["checks"]}
    assert not chk["cycles"]["ok"] and "A" in chk["cycles"]["detail"]
    assert not chk["unreachable"]["ok"] and "X" in chk["unreachable"]["detail"]


async def test_gantt_critical_path_matches_seed(kit):
    r = await run(kit, "site_schedule.mmd")
    assert r["kind"] == "mermaid" and r["facts"]["project_days"] == 52
    assert r["facts"]["critical_path"] == ["A10", "A20", "A50", "A70", "A80", "A90"]
    rows = {x["code"]: x for x in r["structure"]["schedule_rows"]}
    assert rows["A80"]["depends_on"] == ["A30", "A70"] and rows["A30"]["duration_days"] == 24
    assert set(rows["A10"]) >= {"code", "name", "duration_days", "depends_on"}


async def test_single_line_diagram_mmd(kit):
    r = await run(kit, "single_line_diagram.mmd")
    assert r["facts"]["nodes"] == 7 and r["facts"]["start_nodes"] == ["TR"]
    assert {(x["value"], x["unit"]) for x in r["facts"]["ratings"]} >= {(4000.0, "A"), (2500.0, "A"), (600.0, "kVAr")}


# ------------------------------------------------------------------ JSON
async def test_json_boq_odd_keys_and_anomaly(kit):
    r = await run(kit, "boq.json")
    assert r["kind"] == "json" and len(r["structure"]["rows"]) == 5
    first = r["structure"]["rows"][1]
    assert first["description"].startswith("Busduct") and first["qty"] == 120 and first["unit"] == "m" and first["unit_price"] == 21400
    assert r["structure"]["rows"][3]["kind"] == "labour"
    bad = r["structure"]["anomalies"]
    assert len(bad) == 1 and bad[0]["issue"] == "amount_mismatch" and bad[0]["code"] == "E-03"
    assert not r["checks"][0]["ok"]


async def test_json_negative_and_missing_unit():
    doc = {"lines": [{"particulars": "Cable", "nos": -2, "price": 10, "total": -20}, {"item": "Lugs", "qty": 5, "unit_rate": 3, "line_total": 15}]}
    r = await understand(None, json.dumps(doc).encode(), "x.json", sandbox=False)
    issues = {a["issue"] for a in r["structure"]["anomalies"]}
    assert {"negative", "missing_unit"} <= issues


# ------------------------------------------------------------------ PDFs
async def test_datasheet_facts(kit):
    r = await run(kit, "acb_datasheet.pdf")
    f = r["facts"]
    assert r["kind"] == "datasheet" and f["current_a"] == 4000 and f["poles"] == 4 and f["voltage_v"] == 415
    assert f["standard"] == ["IEC 60947-2"] and f["breaking_ka"] == 65 and f["material"] == "copper" and f["mounting"] == "draw-out"


async def test_drawing_title_block_and_tags(kit):
    r = await run(kit, "drawing_LT-SLD-01.pdf")
    f = r["facts"]
    assert r["kind"] == "drawing" and f["drawing_no"] == "LT-SLD-01" and f["revision"] == "B" and f["scale"] == "NTS"
    assert f["title"] == "LT single line diagram" and f["drawn_by"] == "AK"
    assert set(f["tags"]) == {"ACB-01", "BD-2500", "APFC-600"}


# ------------------------------------------------------------------ schedule CSV / XLSX
async def test_csv_schedule(kit):
    r = await run(kit, "schedule.csv")
    assert r["kind"] == "schedule" and r["facts"]["project_days"] == 52 and len(r["structure"]["schedule_rows"]) == 9


async def test_xlsx_schedule():
    openpyxl = pytest.importorskip("openpyxl")
    import io
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Task", "Duration", "Predecessors"])
    ws.append(["Dig", 3, ""]); ws.append(["Pour", 2, "Dig"])
    buf = io.BytesIO(); wb.save(buf)
    r = await understand(None, buf.getvalue(), "plan.xlsx", sandbox=False)
    assert r["kind"] == "schedule" and r["facts"]["project_days"] == 5


# ------------------------------------------------------------------ vision (mocked) and unknown files
def png_bytes():
    return b"\x89PNG\r\n\x1a\n" + b"0" * 50


async def test_vision_off(monkeypatch):
    monkeypatch.setattr(settings(), "gemini_api_key", "")
    r = await understand(None, png_bytes(), "a.png")
    assert r["kind"] == "image" and any("vision off" in w for w in r["warnings"])


async def test_vision_mocked(monkeypatch):
    monkeypatch.setattr(settings(), "gemini_api_key", "fake-key")
    seen = {}

    def handler(req: httpx.Request):
        seen["body"] = json.loads(req.content)
        seen["key"] = req.headers.get("x-goog-api-key")
        text = "```mermaid\nflowchart TD\n  A[Transformer] --> B[ACB 4000A]\n  B --> C[Busduct]\n```"
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": text}]}}]})
    monkeypatch.setattr(vision, "_transport", httpx.MockTransport(handler))
    r = await understand(None, png_bytes(), "a.png")
    assert seen["body"]["contents"][0]["parts"][1]["inlineData"]["mimeType"] == "image/png"
    assert r["kind"] == "image" and r["facts"]["nodes"] == 3 and r["structure"]["source"] == "vision"
    assert any("unverified" in w for w in r["warnings"]) and "fake-key" not in json.dumps(r)


async def test_unknown_file_warns():
    r = await understand(None, b"just some words in a file", "notes.dat")
    assert r["kind"] == "text" and r["warnings"]
    r = await understand(None, bytes(range(256)) * 4, "blob.bin")
    assert r["warnings"]


# ------------------------------------------------------------------ sandbox (mocked)
async def test_big_csv_uses_sandbox(monkeypatch):
    calls = {}

    async def fake(code, files, t):
        calls["files"] = list(files)
        return {"stdout": "", "stderr": "", "exit_code": 0,
                "files": {"profile.json": json.dumps({"rows": 250, "columns": [{"name": "a", "type": "number"}]}).encode()}}
    monkeypatch.setattr(sandbox, "_backend", fake)
    data = ("a,b\n" + "\n".join(f"{i},x{i}" for i in range(250))).encode()
    r = await understand(None, data, "big.csv", sandbox=False)       # big: sandbox even when not asked
    assert calls["files"] == ["data.csv"] and "E2B sandbox" in r["how"] and r["structure"]["profile"]["rows"] == 250


async def test_small_csv_local_when_sandbox_off(monkeypatch):
    monkeypatch.setattr(settings(), "e2b_api_key", "")
    r = await understand(None, b"a,b,c\n1,2,3\n4,5,6\n", "s.csv", sandbox=True)
    assert r["kind"] == "table" and "locally" in r["how"] and r["structure"]["profile"]["rows"] == 2


async def test_sandbox_failure_falls_back(monkeypatch):
    async def broken(code, files, t):
        raise RuntimeError("boom")
    monkeypatch.setattr(sandbox, "_backend", broken)
    data = ("a,b\n" + "\n".join(f"{i},{i}" for i in range(250))).encode()
    r = await understand(None, data, "big.csv")
    assert r["structure"]["profile"]["rows"] == 250 and "locally" in r["how"]


def test_detect_kind():
    assert detect_kind(b"gantt\n title x", "a.txt") == "mermaid" and detect_kind(b'{"a": 1}', "a") == "json"
    assert detect_kind(b"%PDF-1.4", "a.pdf") == "pdf" and detect_kind(b"\x89PNG....", "a") == "image"


# ------------------------------------------------------------------ the skill (DB)
@pytest_asyncio.fixture
async def conn():
    import asyncpg
    c = await asyncpg.connect(os.environ["DATABASE_URL"], statement_cache_size=0)
    await c.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")
    yield c
    await c.close()


@needs_db
async def test_skill_stores_artifact(conn, kit):
    from app.harness.core import SYSTEM, SkillContext, Tracer
    from app.skills.scout.understand_doc import DocIn, understand_doc
    project = await conn.fetchval("SELECT id FROM projects LIMIT 1")
    data = (kit / "site_schedule.mmd").read_bytes()
    doc = await conn.fetchval("INSERT INTO documents (project_id, kind, filename, sha256, content) VALUES ($1,'mermaid','s.mmd',$2,$3) RETURNING id",
                              project, hashlib.sha256(data).hexdigest(), data)
    try:
        env = await understand_doc(SkillContext(conn, SYSTEM, Tracer(conn)), DocIn(document_id=str(doc)))
        assert env.result["facts"]["project_days"] == 52 and env.meta["label"] == "demo"
        assert env.result["claims"][0]["sources"][0]["ref"] == f"documents:{doc}"
        row = await conn.fetchrow("SELECT kind, expires_at > now() + interval '20 hours' ok FROM work_artifacts WHERE id=$1::uuid", env.result["artifact_id"])
        assert row["kind"] == "doc_understanding" and row["ok"]
        env2 = await understand_doc(SkillContext(conn, SYSTEM, Tracer(conn)), DocIn(document_id="00000000-0000-0000-0000-000000000001"))
        assert env2.needs_human
    finally:
        await conn.execute("DELETE FROM work_artifacts WHERE kind='doc_understanding' AND name='understanding:s.mmd'")
        await conn.execute("DELETE FROM documents WHERE id=$1", doc)
