// Backend-for-frontend: forwards /api/proxy/<path> to FastAPI /api/v1/<path> with the session token.
// Streams responses, so Server-Sent Events (live Anatomy) pass straight through.
import { API, token } from "@/lib/server";

async function forward(req: Request, ctx: { params: Promise<{ path: string[] }> }) {
  const { path } = await ctx.params;
  const url = new URL(req.url);
  const t = await token();
  if (!t) return new Response(JSON.stringify({ detail: "not logged in" }), { status: 401, headers: { "Content-Type": "application/json" } });
  const headers: Record<string, string> = { Authorization: `Bearer ${t}` };
  const ct = req.headers.get("content-type");
  if (ct) headers["Content-Type"] = ct;
  const accept = req.headers.get("accept");
  if (accept) headers["Accept"] = accept;
  const init: RequestInit = { method: req.method, headers, cache: "no-store" };
  if (!["GET", "HEAD"].includes(req.method)) init.body = await req.arrayBuffer();   // bytes, so PDF uploads stay intact
  const r = await fetch(`${API}/api/v1/${path.join("/")}${url.search}`, init).catch(() => null);
  if (!r) return new Response(JSON.stringify({ detail: "API not reachable" }), { status: 502 });
  const out = new Headers();
  for (const h of ["content-type", "cache-control", "content-disposition"]) {
    const v = r.headers.get(h);
    if (v) out.set(h, v);
  }
  return new Response(r.body, { status: r.status, headers: out });
}

export const GET = forward;
export const POST = forward;
export const PUT = forward;
export const dynamic = "force-dynamic";
