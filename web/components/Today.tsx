"use client";
import Link from "next/link";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";

export default function Today() {
  const [d, setD] = useState<any>(null);
  const [appr, setAppr] = useState<any[]>([]);
  const [err, setErr] = useState("");
  async function load() {
    const [a, b] = await Promise.all([api("dashboard/today"), api("approvals")]); setD(a); setAppr(b);
  }
  useEffect(() => { load().catch((e) => setErr(e.message)); }, []);
  async function decide(id: string, decision: string) {
    try { await api(`approvals/${id}/${decision}`, { json: {} }); await load(); } catch (e: any) { setErr(e.message); }
  }
  if (!d) return <p className="note">{err || "Loading…"}</p>;
  return (<>
    <h1>Today</h1><p className="sub">{new Date(d.clock).toDateString()} · what the agents need from you</p>
    {err && <p className="err">{err}</p>}
    <div className="grid g4" style={{ marginBottom: 14 }}>
      {[["pending_approvals", "Waiting for your approval"], ["open_findings", "Open findings"], ["open_pos", "Open orders"], ["jobs_running", "Agent runs in progress"]].map(([k, l]) => (
        <div key={k} className="card kpi"><div className="n">{d.kpis[k]}</div><div className="l">{l}</div></div>))}
    </div>
    <div className="grid g-main">
      <div className="card">
        <h2>Agents need you</h2>
        {appr.length === 0 && <p className="note">Nothing waiting for approval.</p>}
        {appr.map((a) => (<div key={a.id} style={{ padding: "10px 0", borderBottom: "1px solid var(--line)" }}>
          <div className="row between"><b>{label(a)}</b><span className="pill human">{a.skill_id}</span></div>
          <p className="note" style={{ margin: "4px 0 8px" }}>{a.title}</p>
          {a.payload?.text && <p className="quote" style={{ fontFamily: "inherit" }}>{a.payload.text}</p>}
          <div className="row"><button className="btn small" onClick={() => decide(a.id, "approve")}>Approve</button>
            <button className="btn ghost small" onClick={() => decide(a.id, "reject")}>Reject</button></div></div>))}
        <h2 style={{ marginTop: 18 }}>Other findings</h2>
        {d.needs_you.map((f: any) => (<p key={f.id} style={{ margin: "6px 0" }}><span className="pill flag">{f.skill_id}</span> {f.title}</p>))}
      </div>
      <div className="card">
        <h2>Recent agent runs</h2>
        {d.jobs.map((j: any) => (<p key={j.id} style={{ margin: "6px 0" }}><Link href={`/anatomy/${j.id}`}>{j.goal}</Link> <span className="note">· {j.status}</span></p>))}
        <h2 style={{ marginTop: 18 }}>Ledger</h2>
        <p className="note">Append-only and hash-chained. Every line below is permanent.</p>
        {d.ledger.map((l: any, i: number) => (<p key={i} className="mono" style={{ margin: "3px 0" }}>{new Date(l.at).toLocaleTimeString()} · {l.actor_type} · {l.event_type}</p>))}
      </div>
    </div></>);
}

function label(a: any) {
  const m: Record<string, string> = { award: "Award a package (creates the order)", send_question: "Send a question to a vendor", follow_up_firm: "Send a firm follow-up", escalate: "Escalate a late order",
    expedite: "Pay to expedite (cannot be undone)", alt_quote_or_switch: "Ask for an alternative quote", equivalent_search: "Search for an equivalent part" };
  return m[a.action] || a.action;
}
