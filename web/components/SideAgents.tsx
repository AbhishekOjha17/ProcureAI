"use client";
// Live agent list in the sidebar: green = working now, blue = on a schedule, grey = off.
import Link from "next/link";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { ago } from "@/lib/agents";
import Avatar from "./Avatar";

export default function SideAgents() {
  const [list, setList] = useState<any[]>([]);
  useEffect(() => {
    const load = () => api("agents").then(setList).catch(() => {});
    load(); const t = setInterval(load, 8000); return () => clearInterval(t);
  }, []);
  return (<>{list.map((a) => (
    <Link key={a.agent} href={`/agents#${a.agent}`} className="agent" title={a.role}>
      <Avatar agent={a.agent} state={a.state} />
      <span style={{ textTransform: "capitalize" }}>{a.agent}</span>
      <small>{a.state === "working" ? "working" : a.last_wakeup ? ago(a.last_wakeup) : a.state === "on_call" ? "on call" : a.state === "not_built" ? "round 2" : a.state === "idle" ? "scheduled" : "paused"}</small>
    </Link>))}</>);
}
