import { NextResponse } from "next/server";
import { API, COOKIE } from "@/lib/server";

export async function POST(req: Request) {
  const body = await req.json();
  const r = await fetch(`${API}/api/v1/auth/login`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  }).catch(() => null);
  if (!r) return NextResponse.json({ detail: "API is not reachable. Is uvicorn running?" }, { status: 502 });
  const data = await r.json();
  if (!r.ok) return NextResponse.json(data, { status: r.status });
  const res = NextResponse.json({ user: data.user });
  res.cookies.set(COOKIE, data.access_token, { httpOnly: true, sameSite: "lax", secure: process.env.NODE_ENV === "production", path: "/", maxAge: 60 * 120 });
  res.cookies.set("cc_user", JSON.stringify(data.user), { sameSite: "lax", path: "/", maxAge: 60 * 120 });
  return res;
}
