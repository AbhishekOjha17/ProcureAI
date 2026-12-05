// Public, no-login forwarder for the driver's share-location page: only /api/v1/t/<code> and /api/v1/t/<code>/ping.
// The code in the link is the only secret; the backend checks it and returns no prices.
import { API } from "@/lib/server";

async function forward(req: Request, ctx: { params: Promise<{ path: string[] }> }) {
  const { path } = await ctx.params;
  if (path.length < 1 || path.length > 2 || (path.length === 2 && path[1] !== "ping") || !/^[a-z0-9]{6,20}$/.test(path[0]))
    return new Response(JSON.stringify({ detail: "not found" }), { status: 404, headers: { "Content-Type": "application/json" } });
  const init: RequestInit = { method: req.method, cache: "no-store", headers: { "Content-Type": "application/json" } };
  if (req.method === "POST") init.body = await req.text();
  const r = await fetch(`${API}/api/v1/t/${path.join("/")}`, init).catch(() => null);
  if (!r) return new Response(JSON.stringify({ detail: "API not reachable" }), { status: 502 });
  return new Response(await r.text(), { status: r.status, headers: { "Content-Type": "application/json" } });
}

export const GET = forward;
export const POST = forward;
export const dynamic = "force-dynamic";
