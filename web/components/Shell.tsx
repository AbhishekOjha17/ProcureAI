// Server component: checks the session cookie, renders the dark agent sidebar.
import Link from "next/link";
import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import type { ReactNode } from "react";
import { Bot, ChartColumnBig, Boxes, ChartNoAxesCombined, LayoutGrid, MapPin, Plug, Settings2, ShieldCheck, Sparkles, Truck, Waypoints } from "lucide-react";
import LogoutButton from "./LogoutButton";
import SideAgents from "./SideAgents";

const NAV: [string, string, any][] = [["/today", "Command center", LayoutGrid], ["/agents", "Agents", Bot], ["/package", "Packages", Boxes],
  ["/orders", "Orders", Truck], ["/track", "Tracking", MapPin], ["/insights", "Insights", ChartColumnBig], ["/analysis", "Ask the data", Sparkles], ["/anatomy", "Anatomy", Waypoints], ["/ops", "Costs and ops", ChartNoAxesCombined], ["/mcp", "MCP", Plug],
  ["/admin", "Access", ShieldCheck]];

export default async function Shell({ children, active, dark }: { children: ReactNode; active?: string; dark?: boolean }) {
  const jar = await cookies();
  if (!jar.get("cc_session")) redirect("/login");
  let user: any = {};
  try { user = JSON.parse(jar.get("cc_user")?.value || "{}"); } catch {}
  const initials = (user.name || "?").split(" ").map((w: string) => w[0]).join("").slice(0, 2);
  return (
    <div className="shell">
      <nav className="side">
        <div className="brand"><img src="/precureai-logo.png" alt="ProcureAI" style={{ height: 30, width: "auto" }} /></div>
        {NAV.map(([href, label, Icon]) => (<Link key={href} href={href} className={`nav ${active === href ? "on" : ""}`}><Icon size={16} strokeWidth={1.8} />{label}</Link>))}
        <div className="sec"><span>Agents</span><Settings2 size={12} /></div>
        <SideAgents />
        <div className="spacer" />
        <div className="who"><span className="av" style={{ background: "#2b2e35" }}>{initials}</span>
          <span style={{ lineHeight: 1.35 }}><span style={{ color: "#fff" }}>{user.name}</span><br />{user.role}</span>
          <span style={{ marginLeft: "auto" }}><LogoutButton /></span></div>
      </nav>
      <main className={`main ${dark ? "dark" : ""}`} style={dark ? { maxWidth: "none", minHeight: "100vh" } : undefined}>{children}</main>
    </div>
  );
}
