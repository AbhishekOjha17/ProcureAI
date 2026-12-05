"""Keep us inside Neon's free storage. Scraped pages and sandbox outputs expire and are deleted."""
from __future__ import annotations

import asyncio
import logging

import asyncpg

from app.config import settings
from app.db.pool import pool

log = logging.getLogger("countercheck.budget")


class StorageFull(Exception):
    pass


async def db_size_mb(conn: asyncpg.Connection) -> float:
    return float(await conn.fetchval("SELECT pg_database_size(current_database())")) / 1_048_576


async def ensure_room(conn: asyncpg.Connection, need_bytes: int = 0) -> None:
    """Call before storing scraped or generated data. Cleans up first; refuses if still over budget."""
    budget = settings().storage_budget_mb
    if await db_size_mb(conn) + need_bytes / 1_048_576 <= budget:
        return
    await cleanup(conn)
    size = await db_size_mb(conn)
    if size + need_bytes / 1_048_576 > budget:
        raise StorageFull(f"database is {size:.0f} MB; budget is {budget} MB. Not storing more scraped/processed data.")


async def cleanup(conn: asyncpg.Connection) -> dict:
    pages = await conn.execute("DELETE FROM web_pages WHERE expires_at < now()")
    arts = await conn.execute("DELETE FROM work_artifacts WHERE expires_at < now() AND NOT keep")
    cache = await conn.execute("DELETE FROM llm_cache WHERE created_at < now() - interval '14 days'")
    return {"web_pages": pages, "work_artifacts": arts, "llm_cache": cache}


async def cleanup_loop(stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            async with pool().acquire() as c:
                r = await cleanup(c)
                if any(not v.endswith(" 0") for v in r.values()):
                    log.info("cleanup: %s", r)
        except Exception:  # noqa: BLE001
            log.exception("cleanup loop error")
        try:
            await asyncio.wait_for(stop.wait(), timeout=600)
        except asyncio.TimeoutError:
            pass
