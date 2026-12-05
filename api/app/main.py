"""Countercheck API.  Run locally (from the api folder):  uvicorn app.main:app --reload"""
from __future__ import annotations

import asyncio
import logging
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import router
from app.config import settings
from app.db.pool import close_pool, open_pool
from app.jobs import runner
from app.mcp import servers as mcp_servers
from app.models import runtime
from app.db import budget
from app.integrations.gmail import gmail_poll_loop
from app.agents.scheduler import scheduler_loop
from app.integrations.telegram import telegram_loop
from app.db.pool import pool
from app.skills.load_all import REGISTRY, sync_registry  # noqa: F401  (fills the skill registry)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

MCP = mcp_servers.build()
MCP_APPS = mcp_servers.asgi_apps(MCP)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await open_pool()
    from app.api.routes import _integrations
    on = _integrations()
    logging.getLogger("countercheck").info(
        "integrations: " + ", ".join(f"{k}={'on' if v else 'off'}" for k, v in on.items() if k not in ("gmail_sender", "email_allow_list"))
        + f", allow-list={on['email_allow_list']} address(es)  (restart after editing .env)")
    m = runtime.load()
    async with pool().acquire() as c:              # new skills get a DB row + default access levels
        await sync_registry(c)
    logging.getLogger("countercheck").info("models: %s", m.status)
    stop = asyncio.Event()
    tasks = []
    async with AsyncExitStack() as stack:
        for s in MCP.values():                       # FastAPI doesn't run mounted apps' lifespans: do it here
            await stack.enter_async_context(s.session_manager.run())
        if settings().run_background_loops:
            tasks = [asyncio.create_task(f(stop)) for f in (runner.job_loop, runner.outbox_loop, runner.herald_loop, budget.cleanup_loop, gmail_poll_loop, scheduler_loop, telegram_loop)]
        try:
            yield
        finally:
            stop.set()
            for t in tasks:
                t.cancel()
            await close_pool()


app = FastAPI(title="Countercheck API", version="0.1.0", lifespan=lifespan,
              description="Vendors make claims. We check the record. Skills are also available over MCP at /mcp/{agent}/mcp.")
app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in settings().cors_origins.split(",")],
                   allow_credentials=True, allow_methods=["*"], allow_headers=["*"])
app.include_router(router)
for name, sub in MCP_APPS.items():
    app.mount(f"/mcp/{name}", sub)


@app.get("/")
async def root():
    return {"name": "Countercheck API", "docs": "/docs", "health": "/api/v1/healthz",
            "mcp": [f"/mcp/{a}/mcp" for a in MCP]}
