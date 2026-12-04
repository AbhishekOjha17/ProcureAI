// Server component: checks the session cookie, renders the sidebar.
import Link from "next/link";
import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import type { ReactNode } from "react";
import LogoutButton from "./LogoutButton";

const NAV = [["/today", "Today"], ["/package", "Packages"], ["/orders", "Orders"], ["/anatomy", "Agent anatomy"], ["/ops", "Ops"], ["/admin", "Admin"]];

export default async function Shell({ children, active, dark }: { children: ReactNode; active?: string; dark?: boolean }) {
  const jar = await cookies();
  if (!jar.get("cc_session")) redirect("/login");
  let user: any = {};
  try { user = JSON.parse(jar.get("cc_user")?.value || "{}"); } catch {}
  return (
    <div className="shell">
      <nav className="side">
        <div className="brand">Countercheck</div>
        <div className="tag">Vendors make claims. We check the record.</div>
        {NAV.map(([href, label]) => (<Link key={href} href={href} className={active === href ? "on" : ""}>{label}</Link>))}
        <div className="spacer" />
        <div className="who">{user.name}<br />{user.role}<br /><LogoutButton /></div>
      </nav>
      <main className={`main ${dark ? "dark" : ""}`} style={dark ? { maxWidth: "none", minHeight: "100vh" } : undefined}>{children}</main>
    </div>
  );
}
