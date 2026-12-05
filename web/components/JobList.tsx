"use client";
// Anatomy index: every run, newest first. A black summary card on top, the runs in a white table below.
import Link from "next/link";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { agentOf, ago } from "@/lib/agents";
import Avatar from "./Avatar";

const STATUS: Record<string, string> = { done: "var(--good)", completed: "var(--good)", running: "var(--accent)", failed: "var(--bad)", waiting: "var(--warn)", needs_human: "var(--warn)", waiting_human: "var(--warn)" };
const WORD: Record<string, string> = { waiting_human: "waiting for a person", needs_human: "waiting for a person" };
const cap = (x: string) => x.charAt(0).toUpperCase() + x.slice(1);

export default function JobList() {
  const [jobs, setJobs] = useState<any[] | null>(null);
  useEffect(() => { api("jobs?limit=30").then(setJobs).catch(() => setJobs([])); }, []);
  const list = jobs || [];
  const by = (j: any) => { const id = j.principal?.id || ""; return id.startsWith("agent:") ? id.slice(6) : null; };
  const own = list.filter((j) => by(j) || j.principal?.kind === "system").length;
  const count = (s: string) => list.filter((j) => j.status === s).length;
  return (<>
    <div style={{ marginBottom: 24 }}><h1>Anatomy</h1><div className="sub" style={{ margin: 0 }}>Every run: who did what, when and why.</div></div>
    <div className="card dark mb"><div className="stats" style={{ ["--n" as any]: 4 }}>
      <div><span className="l">Runs shown</span><span className="n">{list.length}</span></div>
      <div><span className="l">Started by agents</span><span className="n">{own}</span></div>
      <div><span className="l">Running now</span><span className="n">{count("running")}</span></div>
      <div><span className="l">Failed</span><span className="n" style={count("failed") ? { color: "#ff8a5c" } : undefined}>{count("failed")}</span></div>
    </div></div>
    <div className="card">
      {jobs === null && <p className="note">Loading…</p>}
      {jobs !== null && list.length === 0 && <p className="note">No runs yet. Agents start one on their next wake-up.</p>}
      {list.length > 0 && <table><thead><tr><th>Run</th><th>Agent</th><th>Status</th><th>Started by</th><th className="num">When</th></tr></thead>
        <tbody>{list.map((j) => { const a = agentOf(j.template === "check_bids" ? "auditor" : j.template === "watch_orders" || j.template === "tracker_watch" ? "tracker" : by(j) || "conductor");
          return (<tr key={j.id}><td><Link href={`/anatomy/${j.id}`} style={{ fontWeight: 500 }}>{j.goal}</Link>{j.template !== j.goal && <div className="note mono" style={{ marginTop: 2 }}>{j.template}</div>}</td>
            <td><span className="row" style={{ gap: 8, flexWrap: "nowrap", textTransform: "capitalize" }}><Avatar agent={a} size={22} />{a}</span></td>
            <td style={{ color: STATUS[j.status] || "var(--ink)", fontWeight: 500 }}>{WORD[j.status] || j.status}</td>
            <td>{by(j) ? <span>{cap(by(j)!)}, on its own</span> : j.principal?.kind === "system" ? "An event" : <span style={{ color: "var(--warn)" }}>{j.principal?.name || "A person"}</span>}</td>
            <td className="num" style={{ whiteSpace: "nowrap" }}>{ago(j.created_at)}</td></tr>); })}</tbody></table>}
    </div></>);
}
