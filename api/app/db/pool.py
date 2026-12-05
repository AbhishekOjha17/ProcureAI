"""One asyncpg pool per process. Repositories take a connection; nothing else opens connections."""
import json

import asyncpg

from app.config import settings

_pool: asyncpg.Pool | None = None


async def _init(conn: asyncpg.Connection) -> None:
    # jsonb <-> Python dict/list automatically
    await conn.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")
    await conn.set_type_codec("json", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")


async def open_pool() -> asyncpg.Pool:
    global _pool
    if _pool is None:
        s = settings()
        if not s.database_url:
            raise RuntimeError("DATABASE_URL is empty. Put your Neon direct connection string in api/.env")
        # statement_cache_size=0 keeps us safe if someone uses Neon's -pooler URL (PgBouncer transaction mode)
        _pool = await asyncpg.create_pool(s.database_url, min_size=1, max_size=s.db_pool_max,
                                          init=_init, statement_cache_size=0, command_timeout=60,
                                          # Neon drops idle connections; recycle ours before that happens
                                          max_inactive_connection_lifetime=120)
    return _pool


def pool() -> asyncpg.Pool:
    if _pool is None:
        raise RuntimeError("DB pool not opened yet")
    return _pool


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None
