"use client";
// Who to chase hardest. Tracker ranks every open order on the project schedule (a DAG):
// long lead time + no slack + likely late + many later steps waiting = chased every 2 days, firmly.
import { useEffect, useState } from "react";
import { api, runSkill } from "@/lib/api";
import Label from "./Label";
import Tip from "./Tip";
import { ago } from "@/lib/agents";

const TIER: Record<string, { name: string; color: string; soft: string }> = {
  aggressive: { name: "Aggressive", color: "var(--bad)", soft: "var(--bad-soft)" },
  steady: { name: "Steady", color: "var(--warn)", soft: "var(--warn-soft)" },
  relaxed: { name: "Relaxed", color: "var(--muted)", soft: "#f1f2f4" },
};
const PARTS = [
  { k: "lead_time", name: "Lead time", color: "var(--ink)" },
  { k: "critical", name: "No slack", color: "var(--bad)" },
  { k: "late_risk", name: "Late risk", color: "#e3a13b" },
  { k: "blocks", name: "Blocks later steps", color: "#9aa1ab" },
];
const fmt = (iso?: string | null) => iso ? new Date(iso).toLocaleDateString("en-IN", { day: "numeric", month: "short" }) : "";
const by = (s?: string) => (s || "").startsWith("agent:") ? s!.slice(6) : "a person";

export default function FollowupPriority() {
  const [d, setD] = useState<any>(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [hl, setHl] = useState<string | null>(null);
  const load = () => api("skills/tracker.followup_priority/latest").then(setD).catch((e) => setErr(e.message));
  useEffect(() => { load(); }, []);
  const runNow = async () => { setBusy(true); setErr(""); try { await runSkill("tracker.followup_priority", {}); await load(); } catch (e: any) { setErr(e.message); } finally { setBusy(false); } };
  const r = d?.output?.result;
  const orders: any[] = r?.orders || [];
  const count = (t: string) => orders.filter((o) => o.tier === t).length;
  const every = (t: string) => r?.tiers?.find((x: any) => x.name === t)?.every_days;

  return (<div className="card" style={{ marginBottom: 14 }}>
    <div className="row between">
      <h2 style={{ margin: 0 }}>Who to chase hardest <Tip t="Ranks open orders on the project schedule. A 10-day item on the critical path gets chased every 2 days. A 2-day item with slack can wait a week." /></h2>
      <div className="row"><Label kind="demo" />{d?.finished_at && <span className="note">by {by(d.started_by)}, {ago(d.finished_at)}</span>}
        <button className="btn small ghost" onClick={runNow} disabled={busy}>{busy ? "Ranking…" : r ? "Rank again" : "Run now"}</button></div>
    </div>
    {err && <p className="err">{err}</p>}
    {!r && !err && <p className="note">Not ranked yet. Tracker does this every morning.</p>}

    {r && (<>
      <div className="stats" style={{ margin: "18px 0 22px", gridTemplateColumns: "repeat(3, minmax(0, 1fr))" }}>
        {["aggressive", "steady", "relaxed"].map((t) => (<div key={t}>
          <span className="l" style={{ color: TIER[t].color, fontWeight: 600 }}>{TIER[t].name}</span>
          <span className="n fig">{count(t)}</span>
          <span className="d">chase every {every(t)} days</span></div>))}
      </div>

      {r.graph && <Dag g={r.graph} orders={orders} hl={hl} setHl={setHl} />}

      <div style={{ marginTop: 22 }}>
        {orders.map((o, i) => (<div key={o.po_id} onMouseEnter={() => setHl(o.po_id)} onMouseLeave={() => setHl(null)}
          style={{ display: "grid", gridTemplateColumns: "28px minmax(0,1.3fr) minmax(0,1fr) 150px", gap: 16, alignItems: "center",
            padding: "14px 10px", borderTop: "1px solid var(--line)", borderRadius: 10, background: hl === o.po_id ? "#f7f8fa" : undefined }}>
          <span className="fig" style={{ fontSize: 18, color: "var(--faint)" }}>{i + 1}</span>
          <div style={{ minWidth: 0 }}>
            <div className="row" style={{ gap: 8 }}>
              <b style={{ fontWeight: 600 }}>{o.item}</b>
              <span className="pill" style={{ background: TIER[o.tier].soft, color: TIER[o.tier].color, fontWeight: 600 }}>{TIER[o.tier].name}</span>
            </div>
            <div className="note" style={{ marginTop: 4 }}>{o.why}.</div>
          </div>
          <div>
            <ScoreBar parts={o.parts} />
            <div className="note" style={{ marginTop: 6 }}><span className="fig" style={{ color: "var(--ink)" }}>{Math.round(o.score)}</span> of 100</div>
          </div>
          <div style={{ textAlign: "right" }}>
            <div style={{ fontWeight: 600 }}>Every {o.every_days} days</div>
            <div className="note" style={{ marginTop: 2 }}>{o.tone}</div>
            <div className="note" style={{ marginTop: 2 }}>{o.active ? `next ${fmt(o.next_chase)}` : o.tier === "relaxed" ? "only once it looks late" : `starts ${fmt(windowOpens(o))}`}</div>
          </div>
        </div>))}
      </div>

      <div className="row" style={{ gap: 16, marginTop: 14, flexWrap: "wrap" }}>
        {PARTS.map((p) => (<span key={p.k} className="note row" style={{ gap: 6 }}>
          <i style={{ width: 10, height: 10, borderRadius: 3, background: p.color, display: "inline-block" }} />{p.name}</span>))}
      </div>
    </>)}
  </div>);
}

// When a relaxed or not-yet-due order starts getting chased: need-by minus lead time minus 3 days.
function windowOpens(o: any) {
  const t = new Date(o.need_by).getTime() - (Math.round(o.lead_days) + 3) * 86400e3;
  return new Date(Math.max(t, Date.now())).toISOString();
}

function ScoreBar({ parts }: { parts: Record<string, number> }) {
  return (<div style={{ display: "flex", gap: 2, height: 10, background: "#f1f2f4", borderRadius: 4, overflow: "hidden" }}>
    {PARTS.map((p) => parts[p.k] > 0 && (
      <span key={p.k} title={`${p.name}: ${Math.round(parts[p.k])} points`} style={{ width: `${parts[p.k]}%`, background: p.color }} />))}
  </div>);
}

// The schedule as a DAG laid out on a timeline: one row per step, arrows for "must finish first".
// Black = on the critical path. Order bars take their chase colour. Dashed tail = slack.
function Dag({ g, orders, hl, setHl }: { g: any; orders: any[]; hl: string | null; setHl: (s: string | null) => void }) {
  const W = 920, L = 200, R = 30, ROW = 34, TOP = 26;
  const H = TOP + g.nodes.length * ROW + 8;
  const x = (day: number) => L + (day / Math.max(g.project_days, 1)) * (W - L - R);
  const row: Record<string, number> = Object.fromEntries(g.nodes.map((n: any, i: number) => [n.code, TOP + i * ROW + ROW / 2]));
  const node: Record<string, any> = Object.fromEntries(g.nodes.map((n: any) => [n.code, n]));
  const ord: Record<string, any> = Object.fromEntries(orders.map((o) => [o.po_id, o]));
  const ticks = Array.from({ length: Math.floor(g.project_days / 10) + 1 }, (_, i) => i * 10);
  return (<div style={{ overflowX: "auto" }}>
    <svg viewBox={`0 0 ${W} ${H}`} style={{ width: "100%", minWidth: 640, display: "block" }} role="img" aria-label="Project schedule as a dependency graph">
      {ticks.map((t) => (<g key={t}>
        <line x1={x(t)} x2={x(t)} y1={TOP - 6} y2={H - 4} stroke="var(--line)" />
        <text x={x(t)} y={12} textAnchor="middle" fontSize="11" fill="var(--faint)">day {t}</text></g>))}
      {g.edges.map((e: any) => {
        const a = node[e.from], b = node[e.to]; if (!a || !b) return null;
        const x1 = x(a.finish), y1 = row[e.from], x2 = x(b.start), y2 = row[e.to], mx = (x1 + x2) / 2 + 14;
        return <path key={e.from + e.to} d={`M${x1},${y1} C${mx},${y1} ${mx - 28},${y2} ${x2},${y2}`} fill="none"
          stroke={e.critical ? "var(--ink)" : "#c3c8cf"} strokeWidth={e.critical ? 1.6 : 1} markerEnd={`url(#${e.critical ? "ah" : "al"})`} />;
      })}
      <defs>
        <marker id="ah" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto"><path d="M0,0 L8,4 L0,8 z" fill="var(--ink)" /></marker>
        <marker id="al" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto"><path d="M0,0 L8,4 L0,8 z" fill="#c3c8cf" /></marker>
      </defs>
      {g.nodes.map((n: any) => {
        const o = n.po_id ? ord[n.po_id] : null, y = row[n.code], on = o && hl === o.po_id;
        const fill = o ? TIER[o.tier].color : n.critical ? "var(--ink)" : "#cfd3d9";
        return (<g key={n.code} onMouseEnter={() => o && setHl(o.po_id)} onMouseLeave={() => o && setHl(null)} style={{ cursor: o ? "default" : undefined }}>
          <title>{`${n.name}: day ${n.start} to ${n.finish}${n.slack ? `, ${n.slack} days of slack` : ", no slack"}${o ? `. Chase every ${o.every_days} days` : ""}`}</title>
          <text x={L - 12} y={y + 4} textAnchor="end" fontSize="12.5" fill={n.critical || o ? "var(--ink)" : "var(--muted)"} fontWeight={o ? 600 : 400}>{n.name}</text>
          {n.slack > 0 && <line x1={x(n.finish)} x2={x(n.finish + n.slack)} y1={y} y2={y} stroke="#c3c8cf" strokeDasharray="3 3" />}
          {n.slack > 0 && <text x={x(n.finish + n.slack) + 4} y={y + 4} fontSize="10.5" fill="var(--faint)">{n.slack} d slack</text>}
          <rect x={x(n.start)} y={y - 8} width={Math.max(x(n.finish) - x(n.start), 3)} height={16} rx={4} fill={fill}
            stroke={on ? "var(--ink)" : "none"} strokeWidth={2} opacity={hl && o && !on ? 0.45 : 1} />
        </g>);
      })}
    </svg>
    <p className="note" style={{ margin: "6px 0 0" }}>Black steps and arrows are the critical path: if one slips, the project ends later. Coloured bars are orders, in their chase colour.</p>
  </div>);
}
