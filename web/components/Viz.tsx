"use client";
// Four small charts: skill runs as a treemap (Ops), the bid journey as a Sankey (Command center),
// what each bid really costs (Insights), promised vs needed dates (Orders).
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { agentOf, colorOf, inr } from "@/lib/agents";

const DAY = 86400e3;
const day = (iso: string) => new Date(iso + "T00:00:00").getTime();
const fmtD = (t: number) => new Date(t).toLocaleDateString("en-IN", { day: "numeric", month: "short" });

// ---------------------------------------------------------------- Ops: skill runs, agent then skill
// Each agent keeps its own colour; its busiest skill is solid, quieter ones fade toward white.
// Agents under 12% of runs share one "Others" column so nothing is squeezed into a sliver.
const tint = (c: string, pct: number) => `color-mix(in srgb, ${c} ${pct}%, white)`;
export function SkillTreemap({ rows }: { rows: { skill_id: string; runs: number | string }[] }) {
  const groups: Record<string, { skill: string; runs: number }[]> = {};
  for (const r of rows) {
    const agent = agentOf(r.skill_id), [pre, ...rest] = r.skill_id.split(".");
    (groups[agent] ||= []).push({ skill: (pre === agent ? rest.join(".") : r.skill_id).replace(/[._]/g, " "), runs: Number(r.runs) });
  }
  const all = rows.reduce((a, r) => a + Number(r.runs), 0) || 1;
  const cols0 = Object.entries(groups).map(([agent, sk]) => ({ agent, skills: sk.sort((a, b) => b.runs - a.runs), total: sk.reduce((a, x) => a + x.runs, 0) }))
    .sort((a, b) => b.total - a.total);
  const big = cols0.filter((c) => c.total / all >= 0.12), small = cols0.filter((c) => c.total / all < 0.12);
  const tile = (agent: string, sk: { skill: string; runs: number }, i: number, n: number, label?: string) => {
    const pct = n > 1 ? Math.round(100 - (55 * i) / (n - 1)) : 100, light = pct < 88;
    return (<div key={agent + sk.skill} title={`${agent}: ${sk.skill}, ${sk.runs} runs`}
      style={{ flex: `${sk.runs} 1 0`, minHeight: 26, background: tint(colorOf(agent), pct), color: light ? "var(--ink)" : "#fff", borderRadius: 8,
        padding: "5px 9px", overflow: "hidden", fontSize: 12, display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 6 }}>
      <span style={{ whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis", minWidth: 0 }}>{label || sk.skill}</span>
      <span className="fig" style={{ fontWeight: 600 }}>{sk.runs}</span></div>);
  };
  const head = (name: string, total: number, color?: string) => (
    <div className="row" style={{ gap: 6, height: 20, flexWrap: "nowrap", fontSize: 12.5 }}>
      {color && <i style={{ width: 8, height: 8, borderRadius: 99, background: color, flex: "none" }} />}
      <b style={{ fontWeight: 600, textTransform: "capitalize", whiteSpace: "nowrap" }}>{name}</b>
      <span className="note fig">{Math.round((100 * total) / all)}%</span></div>);
  const smallTotal = small.reduce((a, c) => a + c.total, 0);
  return (<div>
    <div style={{ display: "flex", gap: 4, minHeight: 300 }}>
      {big.map((c) => (<div key={c.agent} style={{ flex: `${c.total} 1 0`, minWidth: 0, display: "flex", flexDirection: "column", gap: 4 }}>
        {head(c.agent, c.total, colorOf(c.agent))}
        {c.skills.map((sk, i) => tile(c.agent, sk, i, c.skills.length))}
      </div>))}
      {small.length > 0 && (<div style={{ flex: `${Math.max(smallTotal, all * 0.16)} 1 0`, minWidth: 130, display: "flex", flexDirection: "column", gap: 4 }}>
        {head("Others", smallTotal)}
        {small.flatMap((c) => c.skills.map((sk, i) => tile(c.agent, sk, i, c.skills.length, `${c.agent.charAt(0).toUpperCase() + c.agent.slice(1)}: ${sk.skill}`)))}
      </div>)}
    </div>
    <p className="note" style={{ margin: "10px 0 0" }}>Width = the agent's share of all runs. Each tile is one skill; darker = run more often.</p>
  </div>);
}

// ---------------------------------------------------------------- Command center: where bids drop off
type Node = { id: string; label: string; col: number; tone: "ok" | "bad" | "mid"; who: string[]; y?: number; h?: number; out?: number; inn?: number };
export function BidFlow({ data }: { data?: any }) {
  const [d, setD] = useState<any>(data);
  useEffect(() => { if (!data) api("insights").then(setD).catch(() => {}); }, [data]);
  if (!d) return <p className="note">Loading…</p>;
  const read = new Set<string>((d.lines || []).map((l: any) => l.short));
  const all = [...new Set<string>([...read, ...Object.keys(d.totals || {}), ...Object.keys(d.spec_summary || {})])].sort();
  if (!all.length) return <p className="note">No bids yet.</p>;
  const flagged = new Set<string>((d.flagged_pairs || []).flatMap((p: string) => p.split("")));
  const spec = (v: string) => { const s = d.spec_summary?.[v]; return !s ? "nc" : (s.does_not_comply || 0) + (s.excluded || 0) === 0 ? "ok" : "gap"; };
  const defs: Record<string, Omit<Node, "who">> = {
    rec: { id: "rec", label: "Received", col: 0, tone: "ok" },
    read: { id: "read", label: "Read", col: 1, tone: "ok" }, unread: { id: "unread", label: "Not readable", col: 1, tone: "bad" },
    clean: { id: "clean", label: "No cartel signal", col: 2, tone: "ok" }, flag: { id: "flag", label: "Cartel flag", col: 2, tone: "bad" },
    ok: { id: "ok", label: "Meets spec", col: 3, tone: "ok" }, gap: { id: "gap", label: "Spec gaps", col: 3, tone: "bad" }, nc: { id: "nc", label: "Not checked", col: 3, tone: "mid" },
  };
  const paths = all.map((v) => read.has(v) ? [v, ["rec", "read", flagged.has(v) ? "flag" : "clean", spec(v)]] as const : [v, ["rec", "unread"]] as const);
  const nodes: Record<string, Node> = {};
  const links: Record<string, { a: string; b: string; who: string[] }> = {};
  for (const [v, p] of paths) {
    p.forEach((id, i) => {
      (nodes[id] ||= { ...defs[id], who: [] }).who.push(v);
      if (i) (links[p[i - 1] + ">" + id] ||= { a: p[i - 1], b: id, who: [] }).who.push(v);
    });
  }
  const W = 660, H = 210, NW = 10, GAP = 16, cols = 4;
  const k = (H - GAP * 2) / all.length;
  for (let c = 0; c < cols; c++) {
    let y = 0;
    for (const n of Object.values(nodes).filter((n) => n.col === c)) { n.y = y; n.h = n.who.length * k; n.out = 0; n.inn = 0; y += n.h + GAP; }
  }
  const x = (c: number) => 4 + (c * (W - 150 - NW)) / (cols - 1);
  const fill = (t: string) => t === "bad" ? "var(--bad)" : t === "mid" ? "#9aa1ab" : "var(--ink)";
  return (<svg viewBox={`0 0 ${W} ${H + 8}`} style={{ width: "100%", display: "block", marginTop: 8 }} role="img" aria-label="Where bids drop off">
    {Object.values(links).map((l) => {
      const a = nodes[l.a], b = nodes[l.b], h = l.who.length * k;
      const sy = a.y! + a.out!, ty = b.y! + b.inn!; a.out! += h; b.inn! += h;
      const x0 = x(a.col) + NW, x1 = x(b.col), xm = (x0 + x1) / 2;
      return (<path key={l.a + l.b} d={`M${x0},${sy} C${xm},${sy} ${xm},${ty} ${x1},${ty} L${x1},${ty + h} C${xm},${ty + h} ${xm},${sy + h} ${x0},${sy + h} Z`}
        fill={b.tone === "bad" ? "var(--bad)" : "#9aa1ab"} opacity={b.tone === "bad" ? 0.22 : 0.25}>
        <title>{`${a.label} → ${b.label}: bid ${l.who.join(", ")}`}</title></path>);
    })}
    {Object.values(nodes).map((n) => (<g key={n.id}>
      <rect x={x(n.col)} y={n.y} width={NW} height={Math.max(n.h!, 2)} rx={3} fill={fill(n.tone)}><title>{`${n.label}: bid ${n.who.join(", ")}`}</title></rect>
      <text x={x(n.col) + NW + 6} y={n.y! + Math.min(n.h! / 2, 14) + 4} fontSize="12" fill={n.tone === "bad" ? "var(--bad)" : "var(--ink)"} fontWeight={600}>
        {n.label} <tspan fontWeight={400} fill="var(--muted)">{n.who.length}</tspan></text>
      <text x={x(n.col) + NW + 6} y={n.y! + Math.min(n.h! / 2, 14) + 19} fontSize="11" fill="var(--faint)">{n.who.join(" ")}</text>
    </g>))}
  </svg>);
}

// ---------------------------------------------------------------- Insights: equipment + labour + missing items
export function CostStack({ d, on }: { d: any; on?: Record<string, boolean> }) {
  if (d?.prices_hidden) return <p className="note">Prices are hidden for your role.</p>;
  const names: Record<string, string> = {};
  const sum: Record<string, { eq: number; lab: number }> = {};
  for (const l of d?.lines || []) {
    names[l.short] = l.vendor;
    if (l.amount == null) continue;
    const s = (sum[l.short] ||= { eq: 0, lab: 0 });
    if (l.kind === "labour") s.lab += l.amount; else s.eq += l.amount;
  }
  const rows = Object.entries(sum).filter(([v]) => !on || on[v]).map(([v, s]) => {
    const t = d.totals?.[v]; const lo = t ? t.adjusted_range[0] - t.quoted : 0, hi = t ? t.adjusted_range[1] - t.quoted : 0;
    return { v, ...s, miss: Math.max(0, (lo + hi) / 2), lo: Math.max(0, lo), hi: Math.max(0, hi) };
  }).sort((a, b) => a.eq + a.lab + a.miss - (b.eq + b.lab + b.miss));
  const max = Math.max(1, ...rows.map((r) => r.eq + r.lab + r.miss));
  const pct = (n: number) => `${(100 * n) / max}%`;
  return (<div>
    {rows.map((r) => (<div key={r.v} style={{ display: "grid", gridTemplateColumns: "minmax(0,180px) minmax(0,1fr) 150px", gap: 14, alignItems: "center", padding: "9px 0" }}>
      <div style={{ minWidth: 0 }}><b style={{ fontWeight: 600 }}>Bid {r.v}</b><div className="note" style={{ whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>{names[r.v]}</div></div>
      <div style={{ display: "flex", gap: 2, height: 16 }}>
        <span title={`Equipment ${inr(r.eq)}`} style={{ width: pct(r.eq), background: "var(--ink)", borderRadius: "4px 0 0 4px" }} />
        <span title={`Labour ${inr(r.lab)}`} style={{ width: pct(r.lab), background: "#9aa1ab", borderRadius: r.miss ? 0 : "0 4px 4px 0" }} />
        {r.miss > 0 && <span title={`Missing items, estimated ${inr(r.lo)} to ${inr(r.hi)}`} style={{ width: pct(r.miss), borderRadius: "0 4px 4px 0", border: "1px solid var(--bad)",
          background: "repeating-linear-gradient(135deg, var(--bad) 0 2px, transparent 2px 6px)" }} />}
      </div>
      <div style={{ textAlign: "right" }}><span className="fig" style={{ fontWeight: 600 }}>{inr(r.eq + r.lab + r.miss)}</span>
        <div className="note" style={{ color: r.miss ? "var(--bad)" : undefined }}>{r.miss ? `+${inr(r.lo)} to ${inr(r.hi)} missing` : "nothing missing"}</div></div>
    </div>))}
    <div className="row" style={{ gap: 16, marginTop: 10, flexWrap: "wrap" }}>
      {[["var(--ink)", "Equipment"], ["#9aa1ab", "Labour"]].map(([c, n]) => (<span key={n} className="note row" style={{ gap: 6 }}><i style={{ width: 10, height: 10, borderRadius: 3, background: c }} />{n}</span>))}
      <span className="note row" style={{ gap: 6 }}><i style={{ width: 10, height: 10, borderRadius: 3, border: "1px solid var(--bad)", background: "repeating-linear-gradient(135deg, var(--bad) 0 2px, transparent 2px 5px)" }} />Missing items (estimate)</span>
    </div>
  </div>);
}

// ---------------------------------------------------------------- Orders: promised vs needed
export function DateDumbbell({ pos }: { pos: any[] }) {
  const rows = pos.filter((p) => p.need_by && p.promised_date).map((p) => ({ ...p, n: day(p.need_by), p: day(p.promised_date) }));
  if (!rows.length) return null;
  const lo = Math.min(...rows.flatMap((r) => [r.n, r.p])) - 3 * DAY, hi = Math.max(...rows.flatMap((r) => [r.n, r.p])) + 3 * DAY;
  const W = 660, L = 190, R = 120, ROW = 38, TOP = 24, H = TOP + rows.length * ROW;
  const x = (t: number) => L + ((t - lo) / (hi - lo)) * (W - L - R);
  const ticks: number[] = []; for (let t = lo + 3 * DAY; t <= hi; t += Math.max(7, Math.ceil((hi - lo) / DAY / 6)) * DAY) ticks.push(t);
  return (<svg viewBox={`0 0 ${W} ${H}`} style={{ width: "100%", display: "block" }} role="img" aria-label="Promised date against the date we need it">
    {ticks.map((t) => (<g key={t}><line x1={x(t)} x2={x(t)} y1={TOP - 6} y2={H} stroke="var(--line)" />
      <text x={x(t)} y={12} fontSize="11" textAnchor="middle" fill="var(--faint)">{fmtD(t)}</text></g>))}
    {rows.map((r, i) => {
      const y = TOP + i * ROW + ROW / 2, late = Math.round((r.p - r.n) / DAY), c = late > 0 ? "var(--bad)" : "var(--good)";
      return (<g key={r.id}>
        <title>{`${r.item}: needed ${fmtD(r.n)}, promised ${fmtD(r.p)}`}</title>
        <text x={L - 14} y={y + 4} fontSize="12.5" textAnchor="end" fill="var(--ink)">{r.item.length > 26 ? r.item.slice(0, 25) + "…" : r.item}</text>
        <line x1={x(r.n)} x2={x(r.p)} y1={y} y2={y} stroke={c} strokeWidth={3} opacity={0.35} />
        <circle cx={x(r.n)} cy={y} r={6} fill="#fff" stroke="var(--ink)" strokeWidth={2} />
        <circle cx={x(r.p)} cy={y} r={6} fill={c} />
        <text x={W - R + 14} y={y + 4} fontSize="12" fill={c} fontWeight={600}>{late > 0 ? `${late} days late` : late < 0 ? `${-late} days spare` : "just in time"}</text>
      </g>);
    })}
  </svg>);
}
