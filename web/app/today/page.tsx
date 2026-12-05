import { cookies } from "next/headers";
import Shell from "@/components/Shell";
import CommandCenter from "@/components/CommandCenter";
export default async function Page() {
  let user: any = {};
  try { user = JSON.parse((await cookies()).get("cc_user")?.value || "{}"); } catch {}
  return <Shell active="/today"><CommandCenter name={user.name} /></Shell>;
}
