"use client";
import Gate from "./Gate";
// Command center: what the agents did on their own, what they need from you, and what it cost.
import Link from "next/link";
import { useEffect, useState } from "react";
import { Check, X } from "lucide-react";
import { api } from "@/lib/api";
import { AGENTS, agentOf, ago, colorOf, inr } from "@/lib/agents";
import Avatar from "./Avatar";
import Tip from "./Tip";

const ACTION: Record<string, string> = { send_question: "Ask vendor", send_followup: "Chase vendor", follow_up_firm: "Firm follow-up",
  escalate: "Escalate", expedite: "Pay to expedite", alt_quote_or_switch: "Alternative quote", equivalent_search: "Find equivalent" };

export default function CommandCenter({ name }: { name?: string }) {
  const [d, setD] = useState<any>(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState("");
  const load = () => api("dashboard").then((x) => { setD(x); setErr(""); }).catch((e) => setErr(e.message));
  useEffect(() => { load(); const t = setInterval(load, 6000); return () => clearInterval(t); }, []);
  async function decide(id: string, how: "approve" | "reject") {
    setBusy(id);
    try { await api(`approvals/${id}/${how}`, { json: {} }); await load(); } catch (e: any) { setErr(e.message); } finally { setBusy(""); }
  }
  if (!d) return <p className="note">{err || "Loading…"}</p>;
  const k = d.kpis, c = d.cost;
  const pkgHref = d.funnel.package_id ? `/package/${d.funnel.package_id}` : "/package";
  const hour = new Date().getHours();
  return (<>
    <div className="row between" style={{ marginBottom: 24 }}>
      <div><h1>{hour < 12 ? "Good morning" : hour < 17 ? "Good afternoon" : "Good evening"}{name ? `, ${name.split(" ")[0]}` : ""}</h1>
        <div className="sub" style={{ margin: 0 }}>Agents woke up {k.wakeups_24h} times today and started {k.agent_started_pct ?? 0}% of the work on their own.</div></div>
      {err && <span className="err">{err}</span>}
    </div>

    <div className="grid g6 mb">
      <Kpi l="Waiting on you" n={k.waiting_on_you} tip="Actions agents prepared that need a person: nothing leaves without approval" hot={k.waiting_on_you > 0} />
      <Kpi l="Orders at risk" n={k.orders_at_risk} tip="Promised after the need-by date, or more than 50% likely to arrive late (lead-time forecast)" />
      <Kpi l="Hidden cost found" n={k.hidden_cost_inr ? `${inr(k.hidden_cost_inr[0])}–${inr(k.hidden_cost_inr[1]).replace("₹", "")}` : "hidden"}
        tip="Items a bid left out, priced from the other bids. The cheapest-looking bid isn't the cheapest" />
      <Kpi l="Cover bids" n={k.cover_bid_pairs} tip="Bid pairs Cartel Lens flags: shared misspellings, same author, prices moving together" alert={k.cover_bid_pairs > 0}
        d={k.cover_bid_pairs > 0 ? "Open the pair check" : undefined} href={pkgHref} />
      <Kpi l="Spec gaps" n={k.clause_gaps} tip="Spec clauses a bid fails, excludes, or never mentions" alert={k.clause_gaps > 0}
        d={k.clause_gaps > 0 ? "See them by bidder" : undefined} href="/insights" />
      <Kpi l="Agent-started" n={k.agent_started_pct == null ? "—" : `${k.agent_started_pct}%`} d={`${k.jobs_7d} jobs in 7 days`}
        tip="Share of jobs that agents started on their own (schedule or event), not from a click" />
    </div>

    <div className="grid g-21 mb">
      <div className="card">
        <div className="row between"><h2 style={{ margin: 0 }}>{d.funnel.package || "Bids"}</h2>
          {d.funnel.package_id && <Link className="btn ghost small" href={`/package/${d.funnel.package_id}`}>Open package</Link>}</div>
        <Funnel stages={d.funnel.stages} />
      </div>
      <div className="card dark">
        <div className="row between"><h2 style={{ margin: 0, color: "#fff" }}>Cost today</h2>
          <Tip t={`Free tiers, so nothing is billed. "If paid" uses Groq list prices (${c.prices.source}): 120b $${c.prices["gpt-oss-120b"][0]} in / $${c.prices["gpt-oss-120b"][1]} out per 1M tokens`} /></div>
        <div className="row" style={{ alignItems: "baseline", gap: 8, marginTop: 10 }}><span className="big">${c.usd_actual.toFixed(2)}</span>
          <span style={{ color: "#9ba1aa", fontSize: 12.5 }}>${c.usd_if_paid.toFixed(3)} if paid</span></div>
        <div style={{ margin: "14px 0 6px", fontSize: 12, color: "#9ba1aa" }} className="row between"><span>Groq free quota</span><span>{c.groq_quota_pct}%</span></div>
        <div className="bar"><i style={{ width: `${Math.min(100, c.groq_quota_pct)}%` }} /></div>
        <div className="grid g3" style={{ marginTop: 14, gap: 8, fontSize: 12 }}>
          <Mini l="LLM calls" n={c.llm_calls} s={c.llm_calls ? `${Math.round((100 * c.cached) / c.llm_calls)}% cached` : ""} />
          <Mini l="Tokens" n={c.tokens >= 1000 ? `${(c.tokens / 1000).toFixed(1)}k` : c.tokens} s={c.errors ? `${c.errors} errors` : "0 errors"} />
          <Mini l="Sandbox" n={c.sandbox_runs} s={`${c.sandbox_seconds}s · 7d`} />
        </div>
      </div>
    </div>

    <div className="grid g3 mb" style={{ alignItems: "start" }}>
      <div className="col"><h3>Agents working <span>{d.board.working.length}</span></h3>
        {d.board.working.length === 0 && <div className="tile"><span className="m">All quiet. Next wake-ups on the Agents page.</span></div>}
        {d.board.working.map((j: any) => (<Link key={j.id} href={`/anatomy/${j.id}`} className="tile">
          <div className="row" style={{ gap: 8, marginBottom: 6 }}><Avatar agent={agentOf(j.agent)} size={20} /><span className="t">{j.goal}</span></div>
          <div className="bar"><i style={{ width: `${j.steps ? (100 * j.done) / j.steps : 10}%` }} /></div>
          <div className="m" style={{ marginTop: 6 }}>{j.done}/{j.steps} steps · {by(j.started_by)}</div></Link>))}</div>
      <div className="col"><h3>Needs you <span>{d.board.needs_you.length}</span></h3>
        {d.board.needs_you.length === 0 && <div className="tile"><span className="m">Nothing waiting.</span></div>}
        {d.board.needs_you.map((a: any) => (<div key={a.id} className="tile dark">
          <div className="row between" style={{ marginBottom: 4 }}><span className="row" style={{ gap: 8 }}><Avatar agent={agentOf(a.agent) || "herald"} size={20} />
            <span className="t">{ACTION[a.action] || a.action}{a.to ? `: ${a.to}` : ""}</span></span><span className="m">{ago(a.created_at)}</span></div>
          {a.text && <div className="m" style={{ margin: "6px 0 10px", lineHeight: 1.45 }}>{a.text.length > 150 ? a.text.slice(0, 150) + "…" : a.text}</div>}
          <div className="row"><Gate skill={a.skill_id || ""} need={3}><button className="btn small light" disabled={busy === a.id} onClick={() => decide(a.id, "approve")}><Check size={13} />Approve</button></Gate>
            <button className="btn small" style={{ background: "transparent", borderColor: "#3a3d44" }} disabled={busy === a.id} onClick={() => decide(a.id, "reject")}><X size={13} />Reject</button></div>
        </div>))}</div>
      <div className="col"><h3>Done today <span>{d.board.done.length}</span></h3>
        {d.board.done.map((j: any) => (<Link key={j.id} href={`/anatomy/${j.id}`} className="tile">
          <div className="row" style={{ gap: 8 }}><Avatar agent={agentOf(j.agent)} size={20} /><span className="t">{j.goal}</span></div>
          <div className="m" style={{ marginTop: 4 }}>{by(j.started_by)} · {ago(j.updated_at)}{j.findings ? ` · ${j.findings} finding${j.findings > 1 ? "s" : ""}` : ""}</div></Link>))}</div>
    </div>

    <div className="grid g-main">
      <div className="card"><div className="row between"><h2 style={{ margin: 0 }}>Agent activity</h2>
        <div className="legend">{["auditor", "tracker", "scout", "herald", "conductor"].map((a) => <span key={a}><i style={{ background: AGENTS[a].color }} />{a}</span>)}</div></div>
        <Activity hours={d.activity} /></div>
      <div className="card"><h2>Live</h2>
        {d.feed.length === 0 && <p className="note">Agents haven't woken up yet.</p>}
        {d.feed.slice(0, 9).map((f: any, i: number) => (<div key={i} className="feed-item">
          <time>{new Date(f.at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false })}</time>
          <span className="dotc" style={{ width: 7, height: 7, borderRadius: 9, background: colorOf(f.agent), marginTop: 5, flex: "none" }} />
          <span><b style={{ fontWeight: 600, textTransform: "capitalize" }}>{f.agent}</b> {f.kind === "wakeup" && f.reason !== "manual" ? <span className="note">({f.reason}) </span> : null}{f.text}</span>
        </div>))}
      </div>
    </div>
  </>);
}

const by = (s?: string) => (s || "").startsWith("agent:") ? `started by ${s!.slice(6)}` : s === "system" ? "started by an event" : "started by a person";

function Kpi({ l, n, d, tip, hot, alert, href }: { l: string; n: any; d?: string; tip: string; hot?: boolean; alert?: boolean; href?: string }) {
  const body = (<><div className="l" style={hot ? { color: "#9ba1aa" } : alert ? { color: "var(--bad)", fontWeight: 500 } : undefined}>{l}<Tip t={tip} /></div>
    <div className="n" style={alert ? { color: "var(--bad)", fontSize: 34 } : typeof n === "string" && n.length > 8 ? { fontSize: 21, whiteSpace: "nowrap" } : undefined}>{n}</div>{d && <div className="d" style={alert ? { color: "var(--ink)", fontWeight: 500 } : undefined}>{d}</div>}</>);
  const cls = `card kpi ${hot ? "dark" : ""}`;
  const style = alert ? { boxShadow: "inset 0 0 0 1.5px var(--bad), var(--shadow)" } : undefined;
  return alert && href ? <Link href={href} className={cls} style={style}>{body}</Link> : <div className={cls} style={style}>{body}</div>;
}
function Mini({ l, n, s }: { l: string; n: any; s?: string }) {
  return (<div><div style={{ color: "#9ba1aa" }}>{l}</div><div style={{ fontSize: 17, fontWeight: 600 }}>{n}</div><div style={{ color: "#6f747d", fontSize: 11 }}>{s}</div></div>);
}

// Funnel like the reference: soft blue bands narrowing stage by stage (sqrt scale so 152 lines and 4 bids both read).
function Funnel({ stages }: { stages: { stage: string; n: number }[] }) {
  if (!stages?.length) return null;
  const W = 640, H = 150, max = Math.max(...stages.map((s) => s.n), 1);
  const xs = stages.map((_, i) => (i * W) / (stages.length - 1 || 1));
  const half = (n: number, k: number) => (8 + 56 * Math.sqrt(n / max)) * k;
  const band = (k: number) => {
    const top = xs.map((x, i) => [x, H / 2 - half(stages[i].n, k)]), bot = xs.map((x, i) => [x, H / 2 + half(stages[i].n, k)]);
    const curve = (pts: number[][]) => pts.map((p, i) => i === 0 ? `M${p[0]},${p[1]}` : `C${(pts[i - 1][0] + p[0]) / 2},${pts[i - 1][1]} ${(pts[i - 1][0] + p[0]) / 2},${p[1]} ${p[0]},${p[1]}`).join(" ");
    const rb = [...bot].reverse();
    return `${curve(top)} L${rb[0][0]},${rb[0][1]} ${rb.slice(1).map((p, i) => `C${(rb[i][0] + p[0]) / 2},${rb[i][1]} ${(rb[i][0] + p[0]) / 2},${p[1]} ${p[0]},${p[1]}`).join(" ")} Z`;
  };
  return (<svg viewBox={`-10 -22 ${W + 20} ${H + 30}`} style={{ width: "100%", height: 190, marginTop: 6 }} role="img" aria-label="Bid funnel">
    <path d={band(1)} fill="var(--accent-3)" /><path d={band(0.66)} fill="var(--accent-2)" /><path d={band(0.36)} fill="var(--accent)" />
    {stages.map((s, i) => (<g key={s.stage}>
      <line x1={xs[i]} x2={xs[i]} y1={-4} y2={H + 4} stroke="#fff" strokeWidth={1.5} strokeDasharray="3 4" />
      <text x={Math.min(Math.max(xs[i], 20), W - 20)} y={-10} textAnchor="middle" fontSize={11.5} fill="var(--muted)">{s.stage}</text>
      <rect x={Math.min(Math.max(xs[i] - 22, -8), W - 36)} y={H / 2 - 11} width={44} height={22} rx={11} fill="#fff" />
      <text x={Math.min(Math.max(xs[i], 14), W - 14)} y={H / 2 + 4} textAnchor="middle" fontSize={11.5} fontWeight={600} fill="var(--ink)">{s.n}</text>
    </g>))}
  </svg>);
}

// Steps each agent ran per hour, last 24 hours (stacked).
function Activity({ hours }: { hours: any[] }) {
  const lanes = ["auditor", "tracker", "scout", "herald", "conductor"];
  const now = new Date(); now.setMinutes(0, 0, 0);
  const slots = Array.from({ length: 24 }, (_, i) => new Date(now.getTime() - (23 - i) * 3600e3));
  const byHour: Record<string, any> = {};
  for (const h of hours) byHour[new Date(h.hour).getTime()] = h;
  const tot = (h: any) => lanes.reduce((s, l) => s + (h?.[l] || 0), 0);
  const max = Math.max(1, ...slots.map((s) => tot(byHour[s.getTime()])));
  const W = 640, H = 130, bw = W / 24 - 6;
  return (<svg viewBox={`0 0 ${W} ${H + 20}`} style={{ width: "100%", height: 170, marginTop: 10 }} role="img" aria-label="Agent steps per hour">
    {slots.map((s, i) => {
      const h = byHour[s.getTime()]; let y = H;
      return (<g key={i}>
        <rect x={i * (W / 24) + 3} y={0} width={bw} height={H} rx={5} fill="#f3f4f6" />
        {lanes.map((l) => { const v = h?.[l] || 0; if (!v) return null; const hh = (v / max) * (H - 6); y -= hh;
          return <rect key={l} x={i * (W / 24) + 3} y={y} width={bw} height={hh} rx={4} fill={AGENTS[l].color}><title>{`${l}: ${v} steps`}</title></rect>; })}
        {i % 4 === 3 && <text x={i * (W / 24) + 3 + bw / 2} y={H + 15} textAnchor="middle" fontSize={10.5} fill="var(--faint)">{s.getHours()}:00</text>}
      </g>);
    })}
  </svg>);
}
