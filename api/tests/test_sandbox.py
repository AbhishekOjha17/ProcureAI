"""Sandbox + analyze + price_check tests. No real E2B or FRED: a fake backend runs scripts locally."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

from app.config import settings
from app.integrations import sandbox

pytestmark = pytest.mark.asyncio
needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="DATABASE_URL not set")


async def local_backend(code, files, timeout_s):
    """Run the script with this Python, mapping /home/user/{input,output} to temp dirs."""
    with tempfile.TemporaryDirectory() as d:
        inp, out = Path(d, "input"), Path(d, "output")
        inp.mkdir(); out.mkdir()
        for n, b in files.items():
            (inp / n).write_bytes(b)
        code = code.replace("/home/user/input", str(inp)).replace("/home/user/output", str(out))
        p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=timeout_s)
        return {"stdout": p.stdout, "stderr": p.stderr, "exit_code": p.returncode,
                "files": {f.name: f.read_bytes() for f in out.iterdir()}}


@pytest.fixture
def local(monkeypatch):
    monkeypatch.setattr(sandbox, "_backend", local_backend)


@pytest.fixture
def no_keys(monkeypatch):
    monkeypatch.setattr(settings(), "e2b_api_key", "")
    monkeypatch.setattr(settings(), "fred_api_key", "")


async def test_unavailable(no_keys):
    r = await sandbox.run_python("print(1)")
    assert r["backend"] == "unavailable" and "E2B_API_KEY" in r["stderr"] and r["run_id"] is None


async def test_code_too_long(local):
    r = await sandbox.run_python("x" * 20_001)
    assert r["exit_code"] == 1 and "too long" in r["stderr"]


async def test_output_parsing(monkeypatch):
    png = b"\x89PNG" + b"0" * 100
    async def fake(code, files, t):
        return {"stdout": "hi", "stderr": "", "exit_code": 0,
                "files": {"a.json": b'{"x": 1}', "b.csv": b"c1,c2\n1,2\n3,4\n", "c.png": png, "d.txt": b"note",
                          "big.png": b"0" * 400_000, "e.exe": b"zz"}}
    monkeypatch.setattr(sandbox, "_backend", fake)
    r = await sandbox.run_python("pass")
    o = r["outputs"]
    assert r["backend"] == "e2b" and o["a.json"] == {"x": 1}
    assert o["b.csv"] == {"columns": ["c1", "c2"], "rows": [["1", "2"], ["3", "4"]]}
    assert "png_base64" in o["c.png"] and o["d.txt"] == "note"
    assert "big.png" not in o and "e.exe" not in o


async def test_csv_row_cap_and_total_cap(monkeypatch):
    csv_bytes = ("a\n" + "1\n" * 800).encode()
    async def fake(code, files, t):
        return {"stdout": "", "stderr": "", "exit_code": 0,
                "files": {"r.csv": csv_bytes, "x1.txt": b"a" * 1_500_000, "x2.txt": b"b" * 1_500_000}}
    monkeypatch.setattr(sandbox, "_backend", fake)
    r = await sandbox.run_python("pass")
    assert len(r["outputs"]["r.csv"]["rows"]) == 500
    assert ("x1.txt" in r["outputs"]) != ("x2.txt" in r["outputs"])     # only one fits in 2 MB
    assert "skipped" in r["stderr"]


async def test_backend_exception_is_contained(monkeypatch):
    async def boom(code, files, t):
        raise RuntimeError("secret-key-123")
    monkeypatch.setattr(sandbox, "_backend", boom)
    r = await sandbox.run_python("pass")
    assert r["exit_code"] == 1 and "secret-key-123" not in r["stderr"]


# ------------------------------------------------------------------ DB tests
@pytest_asyncio.fixture
async def conn():
    import asyncpg
    c = await asyncpg.connect(os.environ["DATABASE_URL"], statement_cache_size=0)
    await c.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")
    yield c
    await c.close()


def make_ctx(conn, llm_text=None):
    from app.harness.core import SYSTEM, SkillContext, Tracer
    ctx = SkillContext(conn, SYSTEM, Tracer(conn))
    async def llm(task, messages, **kw):
        if llm_text is None:
            return {"text": "", "fallback_used": True}
        t = llm_text.pop(0) if isinstance(llm_text, list) else llm_text
        return {"text": t, "fallback_used": False}
    ctx.llm = llm
    return ctx


@needs_db
async def test_save_artifacts_and_run_row(conn, local):
    r = await sandbox.run_python('open("/home/user/output/n.txt","w").write("hello")', conn=conn)
    assert r["run_id"]
    ids = await sandbox.save_artifacts(conn, r["outputs"], run_id=r["run_id"], ttl_hours=2)
    row = await conn.fetchrow("SELECT kind, expires_at > now() + interval '1 hour' ok FROM work_artifacts WHERE id=$1::uuid", ids[0])
    assert row["kind"] == "output" and row["ok"]
    await conn.execute("DELETE FROM work_artifacts WHERE id=$1::uuid", ids[0])
    await conn.execute("DELETE FROM sandbox_runs WHERE id=$1::uuid", r["run_id"])


SCRIPT = '''```python
import json
rows = json.load(open("/home/user/input/data.json"))
n = {}
for r in rows:
    n[r["vendor_short"]] = n.get(r["vendor_short"], 0) + 1
json.dump({"answer": "lines per vendor", "table": [{"vendor": k, "lines": v} for k, v in n.items()]},
          open("/home/user/output/result.json", "w"))
```'''


@needs_db
async def test_analyze_end_to_end(conn, local, monkeypatch):
    from app.skills.conductor.analyze import AnalyzeIn, analyze
    monkeypatch.setattr(settings(), "e2b_api_key", "x")
    env = await analyze(make_ctx(conn, SCRIPT), AnalyzeIn(question="lines per vendor"))
    assert env.result["configured"] and env.result["answer"] == "lines per vendor"
    assert env.result["table"] and env.result["artifact_ids"] and env.result["expires_at"]
    assert env.meta["decision"]["attempts"] == 1 and env.meta["decision"]["exit_code"] == 0


@needs_db
async def test_analyze_retry_and_fallback(conn, local, monkeypatch):
    from app.skills.conductor.analyze import AnalyzeIn, analyze
    monkeypatch.setattr(settings(), "e2b_api_key", "x")
    env = await analyze(make_ctx(conn, ["raise SystemExit(3)", SCRIPT]), AnalyzeIn(question="q"))
    assert env.meta["decision"]["attempts"] == 2 and env.result["answer"]
    # LLM unavailable: deterministic script still runs
    env = await analyze(make_ctx(conn, None), AnalyzeIn(question="totals"))
    assert env.result["answer"].startswith("Included line total per vendor")


@needs_db
async def test_analyze_unavailable(conn, no_keys):
    from app.skills.conductor.analyze import AnalyzeIn, analyze
    env = await analyze(make_ctx(conn, None), AnalyzeIn(question="q", dataset="purchase_orders"))
    assert env.result["configured"] is False and env.needs_human and env.result["script"]
    assert env.reason == "E2B_API_KEY not set"


@needs_db
async def test_analyze_hides_prices_for_scoped_role(conn, local, monkeypatch):
    from app.harness.core import Principal, SkillContext, Tracer
    from app.skills.conductor.analyze import AnalyzeIn, load_rows
    role = await conn.fetchval("SELECT role_id FROM role_data_scopes WHERE scope='vendor_prices' AND value='hidden' LIMIT 1")
    if role is None:
        pytest.skip("no role with hidden vendor prices in seed")
    ctx = SkillContext(conn, Principal("user", "u", str(role), "t"), Tracer(conn))
    rows = await load_rows(ctx, AnalyzeIn(question="q"))
    assert rows and "unit_price" not in rows[0] and "amount" not in rows[0]


# ------------------------------------------------------------------ price_check
def fred_transport():
    def handler(request):
        assert request.url.params["series_id"] == "PCU335313335313"
        obs = [{"date": f"2026-{m:02d}-01", "value": str(100 + m)} for m in range(12, 0, -1)]   # newest first
        obs.insert(1, {"date": "2026-99-01", "value": "."})
        return httpx.Response(200, json={"observations": obs})
    return httpx.MockTransport(handler)


class FakeCtx:
    conn = None; job_id = None; step_id = None
    class tracer:
        @staticmethod
        def span(*a, **k):
            from contextlib import asynccontextmanager
            @asynccontextmanager
            async def cm():
                yield {"attrs": {}, "decision": None}
            return cm()


async def test_price_check_local(monkeypatch, no_keys):
    from app.skills.tracker import price_check as pc
    monkeypatch.setattr(settings(), "fred_api_key", "k")
    monkeypatch.setattr(pc, "_transport", fred_transport())
    env = await pc.price_check(FakeCtx(), pc.PriceCheckIn(claimed_increase_pct=12.0, months=6))
    # index: month 12 = 112 vs month 6 = 106 -> +5.66%
    assert env.result["computed_in"] == "local" and env.result["index_pct"] == 5.66
    assert "points above the market" in env.result["verdict"] and env.needs_human
    assert env.sources[0].ref.endswith("PCU335313335313")


async def test_price_check_sandbox_and_ok_claim(monkeypatch):
    from app.skills.tracker import price_check as pc
    monkeypatch.setattr(settings(), "fred_api_key", "k")
    monkeypatch.setattr(pc, "_transport", fred_transport())
    monkeypatch.setattr(sandbox, "_backend", local_backend)
    env = await pc.price_check(FakeCtx(), pc.PriceCheckIn(claimed_increase_pct=6.0, months=6))
    assert env.result["computed_in"] == "sandbox" and not env.needs_human


async def test_price_check_no_key(no_keys):
    from app.skills.tracker import price_check as pc
    env = await pc.price_check(FakeCtx(), pc.PriceCheckIn(claimed_increase_pct=5))
    assert env.result["configured"] is False and env.needs_human


def test_chart_must_use_the_kit():
    from app.skills.conductor.analyze import _kit_ok
    assert _kit_ok("import cc_chart\ncc_chart.bar(['A'], [1])")
    assert _kit_ok("print('no chart at all')")
    assert not _kit_ok("import matplotlib.pyplot as plt\nplt.bar(['A'], [1])")
