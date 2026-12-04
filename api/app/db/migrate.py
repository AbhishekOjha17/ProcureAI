"""Create or update all tables.  Usage (from the api folder):  python -m app.db.migrate"""
import asyncio
from pathlib import Path

import asyncpg

from app.config import settings


async def migrate() -> None:
    sql = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")
    conn = await asyncpg.connect(settings().database_url, statement_cache_size=0)
    try:
        await conn.execute(sql)
        has_vector = await conn.fetchval("SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname='vector')")
        n = await conn.fetchval("SELECT count(*) FROM information_schema.tables WHERE table_schema='public'")
        print(f"schema ok: {n} tables, pgvector={'yes' if has_vector else 'no'}")
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(migrate())
