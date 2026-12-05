"""One MCP server per agent, all inside the FastAPI process, mounted at /mcp/{agent}/mcp.

Every tool checks the caller's x-api-key (role + daily quota) and then calls harness.run(): the same code path
and the same permission checks as the REST API.
"""
from __future__ import annotations

import inspect
import json

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from app.auth.deps import principal_from_api_key
from app.harness import core

AGENTS = ["conductor", "scout", "auditor", "tracker", "receiver"]
OWNER = {"records": "auditor", "docs": "scout"}   # skills whose id prefix is a capability, not an agent


def _tool_for(m: core.Manifest):
    """Build an async function whose signature mirrors the skill's input model, so MCP clients see real parameters."""
    fields = m.input_model.model_fields

    async def tool(ctx: Context, **kwargs) -> str:
        key = (ctx.headers or {}).get("x-api-key")
        if not key:
            return json.dumps({"error": "missing x-api-key header"})
        try:
            principal = await principal_from_api_key(key)
            env = await core.run(m.id, kwargs, principal)
        except core.Forbidden as e:
            return json.dumps({"error": str(e)})
        except Exception as e:  # noqa: BLE001  (HTTPException from auth, validation errors...)
            return json.dumps({"error": getattr(e, "detail", None) or str(e)})
        return env.model_dump_json()

    params = [inspect.Parameter("ctx", inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation=Context)]
    for name, f in fields.items():
        default = inspect.Parameter.empty if f.is_required() else f.default
        params.append(inspect.Parameter(name, inspect.Parameter.KEYWORD_ONLY, default=default, annotation=f.annotation))
    tool.__signature__ = inspect.Signature(params, return_annotation=str)
    tool.__annotations__ = {"ctx": Context, **{n: f.annotation for n, f in fields.items()}, "return": str}
    tool.__name__ = m.name
    return tool


def build() -> dict[str, MCPServer]:
    servers = {a: MCPServer(f"countercheck-{a}", instructions=f"Countercheck {a} agent. Send your API key in the x-api-key header. "
                            "Every result is an envelope {result, sources, confidence, needs_human, reason, meta}.")
               for a in AGENTS}
    for m in core.REGISTRY.values():
        servers[OWNER.get(m.agent, m.agent) if OWNER.get(m.agent, m.agent) in servers else "conductor"].add_tool(
            _tool_for(m), name=m.name, description=m.description)
    _conductor_tools(servers["conductor"])
    return servers


def _conductor_tools(srv: MCPServer) -> None:
    from app.db.pool import pool
    from app.jobs import runner

    async def _who(ctx: Context):
        key = (ctx.headers or {}).get("x-api-key")
        if not key:
            raise ValueError("missing x-api-key header")
        return await principal_from_api_key(key)

    async def run_job(ctx: Context, template: str, package_id: str = "", po_ids: list[str] | None = None) -> str:
        """Start a job. Templates: check_bids (needs package_id), watch_orders (po_ids optional)."""
        try:
            p = await _who(ctx)
            args = {"package_id": package_id} if package_id else {}
            async with pool().acquire() as c:
                if template == "watch_orders":
                    args["po_ids"] = po_ids or [str(r["id"]) for r in await c.fetch("SELECT id FROM purchase_orders WHERE status='open'")]
                job = await runner.create_job(c, template=template, args=args, principal=p)
            return json.dumps({"job_id": str(job), "next": "call get_job with this id"})
        except Exception as e:  # noqa: BLE001
            return json.dumps({"error": getattr(e, "detail", None) or str(e)})

    async def get_job(ctx: Context, job_id: str) -> str:
        """Status of a job and the envelope of every finished step."""
        try:
            await _who(ctx)
            import uuid
            async with pool().acquire() as c:
                j = await c.fetchrow("SELECT id, template, status FROM jobs WHERE id=$1", uuid.UUID(job_id))
                steps = await c.fetch("SELECT step_key, skill_id, status, output FROM job_steps WHERE job_id=$1 ORDER BY step_key", uuid.UUID(job_id))
            return json.dumps({"job": dict(j) if j else None, "steps": [dict(s) for s in steps]}, default=str)
        except Exception as e:  # noqa: BLE001
            return json.dumps({"error": getattr(e, "detail", None) or str(e)})

    srv.add_tool(run_job, name="run_job", description="Start a Countercheck job from a template (check_bids, watch_orders).")
    srv.add_tool(get_job, name="get_job", description="Get a job's status and step results.")


def asgi_apps(servers: dict[str, MCPServer]):
    # Host checks are off because Render/your laptop serve under different host names; auth is the API key.
    sec = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    return {a: s.streamable_http_app(streamable_http_path="/mcp", stateless_http=True, json_response=True,
                                     transport_security=sec) for a, s in servers.items()}
