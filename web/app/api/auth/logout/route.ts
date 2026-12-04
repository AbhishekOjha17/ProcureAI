import { NextResponse } from "next/server";
import { COOKIE } from "@/lib/server";

export async function POST() {
  const res = NextResponse.json({ ok: true });
  res.cookies.delete(COOKIE);
  res.cookies.delete("cc_user");
  return res;
}
