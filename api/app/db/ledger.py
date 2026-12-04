"""Append-only, hash-chained event log.  Every row stores the hash of the row before it."""
import hashlib
import json
from typing import Any

import asyncpg

LEDGER_LOCK = 4242  # advisory lock id: serialises writers so the chain never forks


def _hash(prev: str | None, event_type: str, subject: str, payload: dict) -> str:
    body = (prev or "") + "|" + event_type + "|" + subject + "|" + json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256(body.encode()).hexdigest()


async def append(conn: asyncpg.Connection, *, actor_type: str, actor_id: str, event_type: str,
                 subject: str, payload: dict[str, Any] | None = None, project_id=None) -> str:
    payload = payload or {}
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock($1)", LEDGER_LOCK)
        prev = await conn.fetchval("SELECT hash FROM ledger_events ORDER BY id DESC LIMIT 1")
        h = _hash(prev, event_type, subject, payload)
        await conn.execute(
            """INSERT INTO ledger_events (project_id, actor_type, actor_id, event_type, subject, payload, prev_hash, hash)
               VALUES ($1,$2,$3,$4,$5,$6,$7,$8)""",
            project_id, actor_type, str(actor_id), event_type, subject, payload, prev, h)
    return h


async def verify(conn: asyncpg.Connection) -> dict:
    """Recompute the whole chain; report the first broken link, if any."""
    prev = None
    n = 0
    for r in await conn.fetch("SELECT id, event_type, subject, payload, prev_hash, hash FROM ledger_events ORDER BY id"):
        n += 1
        if r["prev_hash"] != prev or _hash(prev, r["event_type"], r["subject"], r["payload"]) != r["hash"]:
            return {"ok": False, "checked": n, "broken_at_id": r["id"]}
        prev = r["hash"]
    return {"ok": True, "checked": n}
