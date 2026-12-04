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
from app.skills.load_all import REGISTRY  # noqa: F401  (fills the skill registry)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

MCP = mcp_servers.build()
MCP_APPS = mcp_servers.asgi_apps(MCP)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await open_pool()
    m = runtime.load()
    logging.getLogger("countercheck").info("models: %s", m.status)
    stop = asyncio.Event()
    tasks = []
    async with AsyncExitStack() as stack:
        for s in MCP.values():                       # FastAPI doesn't run mounted apps' lifespans: do it here
            await stack.enter_async_context(s.session_manager.run())
        if settings().run_background_loops:
            tasks = [asyncio.create_task(f(stop)) for f in (runner.job_loop, runner.outbox_loop, runner.herald_loop)]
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
