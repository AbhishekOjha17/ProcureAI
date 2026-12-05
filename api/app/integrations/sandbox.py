"""Cloud sandbox (E2B) where agents run Python scripts they wrote themselves.

Contract for scripts: read inputs from /home/user/input/, write results to /home/user/output/.
We never pass our own env vars or keys into the sandbox, and the sandbox has no internet access.
"""
from __future__ import annotations

import base64
import csv
import io
import json
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

from app.config import settings

MAX_CODE_CHARS = 20_000
MAX_TOTAL_OUTPUT = 2 * 1024 * 1024       # all downloaded files together
MAX_PNG_B64 = 300 * 1024                 # bigger charts are skipped
MAX_CSV_ROWS = 500
MAX_LOG = 20_000                         # stdout / stderr stored
INPUT_DIR = "/home/user/input"
OUTPUT_DIR = "/home/user/output"
KEEP_EXT = (".json", ".csv", ".png", ".txt")

# backend(code, files, timeout_s) -> {"stdout", "stderr", "exit_code", "files": {name: bytes}}
# Tests replace this with a fake.
Backend = Callable[[str, dict, int], Awaitable[dict]]


def configured() -> bool:
    return bool(settings().e2b_api_key)


async def _e2b_backend(code: str, files: dict[str, bytes], timeout_s: int) -> dict:
    from e2b_code_interpreter import AsyncSandbox

    sbx = await AsyncSandbox.create(api_key=settings().e2b_api_key, timeout=timeout_s + 30,
                                    allow_internet_access=False)
    try:
        await sbx.files.make_dir(INPUT_DIR)
        await sbx.files.make_dir(OUTPUT_DIR)
        for name, data in (files or {}).items():
            await sbx.files.write(f"{INPUT_DIR}/{name}", data)
        ex = await sbx.run_code(code, timeout=timeout_s)
        stdout = "".join(ex.logs.stdout)
        stderr = "".join(ex.logs.stderr)
        if ex.error:
            stderr += f"\n{ex.error.name}: {ex.error.value}\n{ex.error.traceback}"
        out: dict[str, bytes] = {}
        total = 0
        for e in await sbx.files.list(OUTPUT_DIR):
            if e.type is not None and getattr(e.type, "value", str(e.type)) != "file":
                continue
            if not e.name.lower().endswith(KEEP_EXT) or total + e.size > MAX_TOTAL_OUTPUT:
                continue
            out[e.name] = bytes(await sbx.files.read(f"{OUTPUT_DIR}/{e.name}", format="bytes"))
            total += len(out[e.name])
        return {"stdout": stdout, "stderr": stderr, "exit_code": 1 if ex.error else 0, "files": out}
    finally:
        try:
            await sbx.kill()
        except Exception:
            pass


_backend: Backend = _e2b_backend


def parse_output(name: str, data: bytes) -> Any:
    """json -> object, csv -> {columns, rows (first 500)}, png -> base64 if small, txt -> str. None = skip."""
    n = name.lower()
    try:
        if n.endswith(".json"):
            return json.loads(data.decode("utf-8"))
        if n.endswith(".csv"):
            rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig"))))
            if not rows:
                return {"columns": [], "rows": []}
            return {"columns": rows[0], "rows": rows[1:1 + MAX_CSV_ROWS]}
        if n.endswith(".png"):
            b64 = base64.b64encode(data).decode()
            return {"png_base64": b64} if len(data) <= MAX_PNG_B64 else None
        if n.endswith(".txt"):
            return data.decode("utf-8", errors="replace")
    except (ValueError, csv.Error):
        return None
    return None


def _unavailable(msg: str) -> dict:
    return {"backend": "unavailable", "stdout": "", "stderr": msg, "exit_code": None, "duration_ms": 0,
            "outputs": {}, "run_id": None}


async def run_python(code: str, *, files: dict[str, bytes] | None = None, timeout_s: int = 60, conn=None,
                     job_id=None, step_id=None, skill_id=None) -> dict:
    """Run a script in the sandbox. Never raises for sandbox problems; look at backend / exit_code / stderr."""
    if len(code) > MAX_CODE_CHARS:
        res = _unavailable(f"script too long ({len(code)} chars, limit {MAX_CODE_CHARS})")
        res["exit_code"] = 1
    elif _backend is _e2b_backend and not configured():
        res = _unavailable("E2B_API_KEY not set: the sandbox is not available")
    else:
        t0 = time.perf_counter()
        try:
            raw = await _backend(code, files or {}, timeout_s)
            backend, err = "e2b", None
        except Exception as e:  # SDK / network problem: report the type only, never details that could hold keys
            raw, backend, err = {"stdout": "", "stderr": "", "exit_code": 1, "files": {}}, "e2b", type(e).__name__
        outputs: dict[str, Any] = {}
        total = 0
        notes = []
        for name, data in (raw.get("files") or {}).items():
            if total + len(data) > MAX_TOTAL_OUTPUT:
                notes.append(f"output {name} skipped: over the {MAX_TOTAL_OUTPUT // 1024} KB total limit")
                continue
            parsed = parse_output(name, data)
            if parsed is None:
                notes.append(f"output {name} skipped (unreadable or too large)")
                continue
            total += len(data)
            outputs[name] = parsed
        stderr = raw.get("stderr") or ""
        if err:
            stderr += f"\nsandbox error: {err}"
        if notes:
            stderr += "\n" + "\n".join(notes)
        res = {"backend": backend, "stdout": raw.get("stdout") or "", "stderr": stderr,
               "exit_code": raw.get("exit_code"), "duration_ms": int((time.perf_counter() - t0) * 1000),
               "outputs": outputs, "run_id": None}
    if conn is not None:
        rid = await conn.fetchval(
            """INSERT INTO sandbox_runs (job_id, step_id, skill_id, backend, code, stdout, stderr, exit_code, duration_ms)
               VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9) RETURNING id""",
            _uuid(job_id), _uuid(step_id), skill_id, res["backend"], code, res["stdout"][:MAX_LOG],
            res["stderr"][:MAX_LOG], res["exit_code"], res["duration_ms"])
        res["run_id"] = str(rid)
    return res


def _uuid(v):
    if v is None or isinstance(v, uuid.UUID):
        return v
    return uuid.UUID(str(v))


async def save_artifacts(conn, outputs: dict, *, run_id, job_id=None, step_id=None, ttl_hours: int | None = None) -> list:
    """Store each sandbox output as a work_artifacts row that expires. Returns the new ids."""
    from app.db.budget import ensure_room

    contents = {}
    for name, val in outputs.items():
        contents[name] = val if isinstance(val, (dict, list)) else {"text": str(val)}
    sizes = {n: len(json.dumps(c, default=str)) for n, c in contents.items()}
    await ensure_room(conn, sum(sizes.values()))
    expires = datetime.now(timezone.utc) + timedelta(hours=ttl_hours or settings().artifact_ttl_hours)
    ids = []
    for name, content in contents.items():
        low = name.lower()
        kind = "table" if low.endswith(".csv") else "chart" if low.endswith(".png") else "output"
        mime = {"csv": "text/csv", "png": "image/png", "txt": "text/plain"}.get(low.rsplit(".", 1)[-1], "application/json")
        rid = await conn.fetchval(
            """INSERT INTO work_artifacts (job_id, step_id, sandbox_run_id, kind, name, mime, content, bytes, expires_at)
               VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9) RETURNING id""",
            _uuid(job_id), _uuid(step_id), _uuid(run_id), kind, name, mime, content, sizes[name], expires)
        ids.append(str(rid))
    return ids
