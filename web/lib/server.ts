// Server-only helpers: the JWT lives in an httpOnly cookie and is attached here, never in the browser.
import { cookies } from "next/headers";

export const API = process.env.API_BASE_URL || "http://localhost:8000";
export const COOKIE = "cc_session";

export async function token(): Promise<string | undefined> {
  return (await cookies()).get(COOKIE)?.value;
}
