"""Create a new MCP API key (role: Outside agent) without wiping anything.
Usage (api folder, venv active):  python -m seed.new_api_key "My laptop Claude Desktop"
"""
import asyncio
import hashlib
import secrets
import sys

import asyncpg

from app.config import settings


async def main(name: str) -> None:
    conn = await asyncpg.connect(settings().database_url, statement_cache_size=0)
    try:
        role = await conn.fetchrow("SELECT id, org_id FROM roles WHERE name='Outside agent (MCP)'")
        if role is None:
            raise SystemExit("run  python -m seed.load  first")
        raw = "cc_live_" + secrets.token_urlsafe(24)
        await conn.execute("INSERT INTO api_keys (org_id, role_id, name, key_prefix, key_hash, daily_quota) VALUES ($1,$2,$3,$4,$5,500)",
                           role["org_id"], role["id"], name, raw[:12], hashlib.sha256(raw.encode()).hexdigest())
        print("New MCP API key (shown once):", raw)
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "MCP client"))
