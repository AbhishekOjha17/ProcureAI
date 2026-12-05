"use client";
// Anatomy index: every run, newest first. A black summary card on top, the runs in a white table below.
// Runs in a row by the same agent for the same starter fold into one line you can open.
import Link from "next/link";
import { Fragment, useEffect, useState } from "react";
import { ChevronDown, ChevronRight } from "lucide-react";
import { api } from "@/lib/api";
import { agentOf, ago } from "@/lib/agents";
import Avatar from "./Avatar";

const STATUS: Record<string, string> = { done: "var(--good)", completed: "var(--good)", running: "var(--accent)", failed: "var(--bad)", waiting: "var(--warn)", needs_human: "var(--warn)", waiting_human: "var(--warn)" };
const WORD: Record<string, string> = { waiting_human: "waiting for a person", needs_human: "waiting for a person" };
const cap = (x: string) => x.charAt(0).toUpperCase() + x.slice(1);
const by = (j: any) => { const id = j.principal?.id || ""; return id.startsWith("agent:") ? id.slice(6) : null; };
// "single" jobs run one skill: name them after it ("Price check"), and give them to the skill's agent
const title = (j: any) => j.template === "single" && j.skill ? cap(j.skill.split(".").slice(1).join(" ").replace(/_/g, " ")) : j.goal;
const agentFor = (j: any) => agentOf(j.template === "check_bids" ? "auditor" : j.template === "watch_orders" || j.template === "tracker_watch" ? "tracker"
  : j.template === "single" && j.skill ? j.skill : by(j) || "conductor");
const starter = (j: any) => by(j) ? `${cap(by(j)!)}, on its own` : j.principal?.kind === "system" ? "An event" : j.principal?.name || "A person";

export default function JobList() {
  const [jobs, setJobs] = useState<any[] | null>(null);
  const [open, setOpen] = useState<Record<string, boolean>>({});
  useEffect(() => { api("jobs?limit=60").then(setJobs).catch(() => setJobs([])); }, []);
  const list = jobs || [];
  const own = list.filter((j) => by(j) || j.principal?.kind === "system").length;
  const count = (s: string) => list.filter((j) => j.status === s).length;
  const groups: any[][] = [];
  for (const j of list) {
    const g = groups[groups.length - 1], key = (x: any) => [agentFor(x), starter(x)].join("|");
    if (g && key(g[0]) === key(j)) g.push(j); else groups.push([j]);
  }
  const row = (j: any, sub = false, n = 1, gid = "", g: any[] = []) => {
    const a = agentFor(j), isHead = n > 1;
    const names = [...new Set(g.map(title))];
    const label = isHead ? (names.length === 1 ? names[0] : `${names[0]} and ${names.length - 1} more`) : title(j);
    const st = isHead ? Object.entries(g.reduce((m: any, x: any) => ({ ...m, [x.status]: (m[x.status] || 0) + 1 }), {})) : [];
    return (<tr key={j.id + (isHead ? "h" : "")} style={sub ? { background: "#f7f8fa" } : undefined}>
      <td style={sub ? { paddingLeft: 34 } : undefined}>
        <div className="row" style={{ gap: 8, flexWrap: "nowrap" }}>
          {isHead && <button className="btn small ghost" style={{ padding: "2px 6px" }} onClick={() => setOpen({ ...open, [gid]: !open[gid] })} aria-label={open[gid] ? "Hide runs" : "Show runs"}>
            {open[gid] ? <ChevronDown size={14} /> : <ChevronRight size={14} />}</button>}
          {isHead ? <span style={{ fontWeight: 500, cursor: "pointer" }} onClick={() => setOpen({ ...open, [gid]: !open[gid] })}>{label}</span> : <Link href={`/anatomy/${j.id}`} style={{ fontWeight: 500 }}>{label}</Link>}
          {isHead && <span className="pill demo">{n} runs</span>}
        </div>
        {!sub && !isHead && j.template !== "single" && j.template !== j.goal && <div className="note mono" style={{ marginTop: 2, marginLeft: isHead ? 36 : 0 }}>{j.template}</div>}
      </td>
      <td>{!sub && <span className="row" style={{ gap: 8, flexWrap: "nowrap", textTransform: "capitalize" }}><Avatar agent={a} size={22} />{a}</span>}</td>
      <td style={{ color: STATUS[j.status] || "var(--ink)", fontWeight: 500 }}>{isHead && st.length > 1
        ? st.map(([k, c]: any) => <span key={k} style={{ color: STATUS[k] || "var(--ink)", marginRight: 8 }}>{c} {WORD[k] || k}</span>)
        : WORD[j.status] || j.status}</td>
      <td>{!sub && (by(j) || j.principal?.kind === "system" ? starter(j) : <span style={{ color: "var(--warn)" }}>{starter(j)}</span>)}</td>
      <td className="num" style={{ whiteSpace: "nowrap" }}>{isHead && ago(g[g.length - 1].created_at) !== ago(j.created_at) ? `${ago(g[g.length - 1].created_at)} to ${ago(j.created_at)}` : ago(j.created_at)}</td></tr>);
  };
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
        <tbody>{groups.map((g) => { const gid = g[0].id;
          return (<Fragment key={gid}>
            {row(g[0], false, g.length, gid, g)}
            {g.length > 1 && open[gid] && g.map((j) => row(j, true))}
          </Fragment>); })}</tbody></table>}
    </div></>);
}
