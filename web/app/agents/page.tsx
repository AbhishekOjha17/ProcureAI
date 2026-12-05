import { cookies } from "next/headers";
import Shell from "@/components/Shell";
import AgentsPage from "@/components/AgentsPage";
export default async function Page() {
  let user: any = {};
  try { user = JSON.parse((await cookies()).get("cc_user")?.value || "{}"); } catch {}
  return <Shell active="/agents"><AgentsPage admin={!!user.is_admin} /></Shell>;
}
