"use client";
// Interactive insights: filters in one row, 4 KPIs, 4 charts with hover, and one call to action computed from the data.
// Colours follow the vendor (never its rank), from a colour-blind-checked palette; one axis per chart.
import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import { api } from "@/lib/api";
import { inr } from "@/lib/agents";
import Tip from "./Tip";

const PAL = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"];
const VIEWS = { total: "Total quoted", labour: "Labour share", left_out: "Items left out" } as const;
type View = keyof typeof VIEWS;

export default function Insights() {
  const [d, setD] = useState<any>(null);
  const [err, setErr] = useState("");
  const [on, setOn] = useState<Record<string, boolean>>({});
  const [kind, setKind] = useState("all");
  const [view, setView] = useState<View>("total");
  const [tip, setTip] = useState<{ x: number; y: number; t: string } | null>(null);
  useEffect(() => { api("insights").then((x) => {
    // numbers arrive as JSON strings (exact decimals): make them numbers once
    x.lines = x.lines.map((l: any) => ({ ...l, qty: l.qty == null ? null : Number(l.qty), unit_price: l.unit_price == null ? null : Number(l.unit_price), amount: l.amount == null ? null : Number(l.amount) }));
    setD(x); setOn(Object.fromEntries([...new Set(x.lines.map((l: any) => l.short))].map((v: any) => [v, true]))); }).catch((e) => setErr(e.message)); }, []);

  const vendors: string[] = useMemo(() => d ? [...new Set<string>(d.lines.map((l: any) => l.short))].sort() : [], [d]);
  const color = (v: string) => PAL[vendors.indexOf(v) % PAL.length];
  const names = useMemo(() => Object.fromEntries((d?.lines || []).map((l: any) => [l.short, l.vendor])), [d]);
  const lines = useMemo(() => (d?.lines || []).filter((l: any) => on[l.short] && (kind === "all" || l.kind === kind)), [d, on, kind]);
  const sel = vendors.filter((v) => on[v]);

  // per vendor: quoted, equipment, labour, left out (excluded lines), and like-for-like (left-out lines priced at the others' median)
  const per = useMemo(() => {
    const med: Record<string, number> = {};
    const byCode: Record<string, number[]> = {};
    for (const l of lines) if (l.unit_price != null) (byCode[l.code] ||= []).push(l.amount);
    for (const [c, xs] of Object.entries(byCode)) { const s = [...xs].sort((a, b) => a - b); med[c] = s[Math.floor(s.length / 2)]; }
    return sel.map((v) => {
      const ls = lines.filter((l: any) => l.short === v);
      const eq = ls.filter((l: any) => l.kind !== "labour" && l.amount != null).reduce((a: number, l: any) => a + l.amount, 0);
      const lab = ls.filter((l: any) => l.kind === "labour" && l.amount != null).reduce((a: number, l: any) => a + l.amount, 0);
      const out = ls.filter((l: any) => l.unit_price == null);
      return { v, eq, lab, total: eq + lab, out: out.length, outItems: out.map((l: any) => l.code), fair: eq + lab + out.reduce((a: number, l: any) => a + (med[l.code] || 0), 0) };
    });
  }, [lines, sel.join()]);  // eslint-disable-line react-hooks/exhaustive-deps

  const spreads = useMemo(() => {
    const g: Record<string, any[]> = {};
    for (const l of lines) if (l.amount != null) (g[l.code] ||= []).push(l);
    return Object.entries(g).filter(([, xs]) => xs.length > 1).map(([code, xs]) => {
      const s = [...xs].sort((a, b) => a.amount - b.amount);
      return { code, desc: s[0].description, lo: s[0], hi: s[s.length - 1], spread: s[s.length - 1].amount - s[0].amount };
    }).sort((a, b) => b.spread - a.spread).slice(0, 8);
  }, [lines]);

  if (!d) return <p className="note">{err || "Loading…"}</p>;
  const hidden = d.prices_hidden;
  const best = [...per].sort((a, b) => a.fair - b.fair)[0];
  const cheapest = [...per].sort((a, b) => a.total - b.total)[0];
  const spreadPct = per.length > 1 ? (100 * (Math.max(...per.map((p) => p.fair)) - Math.min(...per.map((p) => p.fair)))) / Math.min(...per.map((p) => p.fair)) : 0;
  const late = (d.orders || []).filter((o: any) => o.p_late > 0.5);
  const show = (e: React.MouseEvent, t: string) => { const r = (e.currentTarget as Element).closest(".card")!.getBoundingClientRect(); setTip({ x: e.clientX - r.left + 12, y: e.clientY - r.top + 12, t }); };
  const hide = () => setTip(null);
  const Tooltip = () => tip ? <div className="ttip" style={{ left: tip.x, top: tip.y }}>{tip.t.split("\n").map((l, i) => <div key={i}>{l}</div>)}</div> : null;

  // CTA: the single most useful next move the data supports
  const cta = cheapest && best && cheapest.v !== best.v
    ? { text: `${names[cheapest.v]} looks cheapest but leaves out ${cheapest.out} item${cheapest.out === 1 ? "" : "s"}. Like for like, ${names[best.v]} is lower.`, go: `/package/${d.package?.id}`, label: "Ask about the gap" }
    : cheapest && cheapest.out ? { text: `${names[cheapest.v]} is cheapest, but ${cheapest.out} item${cheapest.out === 1 ? " is" : "s are"} not priced (${cheapest.outItems.slice(0, 3).join(", ")}). Get it in writing before award.`, go: `/package/${d.package?.id}`, label: "Ask the one question" }
    : d.pending.length ? { text: `${d.pending.length} action${d.pending.length > 1 ? "s" : ""} prepared by agents ${d.pending.length > 1 ? "are" : "is"} waiting for you.`, go: "/today", label: "Review now" }
    : { text: `${late.length} order${late.length === 1 ? "" : "s"} likely late.`, go: "/orders", label: "See orders" };

  return (<>
    <div className="row between" style={{ marginBottom: 14 }}><div><h1>Insights</h1><div className="sub" style={{ margin: 0 }}>{d.package?.name} · {lines.length} lines in view</div></div></div>

    <div className="card row" style={{ marginBottom: 14, gap: 14 }}>
      <span className="note">Bidders</span>
      {vendors.map((v) => (<button key={v} onClick={() => setOn({ ...on, [v]: !on[v] })} className="chip" title={names[v]}
        style={{ borderColor: on[v] ? color(v) : "var(--line)", background: on[v] ? color(v) + "1a" : "#fff", color: on[v] ? "var(--ink)" : "var(--faint)" }}>
        <i style={{ background: on[v] ? color(v) : "#d5d9df" }} />{v}</button>))}
      <span className="note" style={{ marginLeft: 10 }}>Lines</span>
      <select value={kind} onChange={(e) => setKind(e.target.value)} style={{ width: 140 }}><option value="all">All</option><option value="equipment">Equipment</option><option value="labour">Labour</option></select>
      <span className="note" style={{ marginLeft: 10 }}>Compare by</span>
      <div className="tabs" style={{ margin: 0 }}>{(Object.keys(VIEWS) as View[]).map((k) => <button key={k} className={view === k ? "on" : ""} onClick={() => setView(k)}>{VIEWS[k]}</button>)}</div>
    </div>

    <div className="grid g4" style={{ marginBottom: 14 }}>
      <K l="Lowest like-for-like" n={hidden ? "hidden" : best ? inr(best.fair) : "—"} d={best ? names[best.v] : ""} t="Each bid with its left-out items priced at what the other bidders charged (median)." />
      <K l="Gap between bids" n={hidden ? "hidden" : `${spreadPct.toFixed(1)}%`} d="highest vs lowest, like for like" t="A very small gap between independent bidders can itself be a warning sign; see Cartel Lens." />
      <K l="Items left out" n={per.reduce((a, p) => a + p.out, 0)} d={per.filter((p) => p.out).map((p) => `${p.v}: ${p.out}`).join(" · ") || "none"} t="Lines a bidder marked excluded or did not price." />
      <K l="Orders likely late" n={`${late.length} / ${(d.orders || []).length}`} d="more than 50% chance" t="From the lead-time forecast (simulated on synthetic delivery history)." />
    </div>

    <div className="grid g2" style={{ marginBottom: 14 }}>
      <div className="card" style={{ position: "relative" }} onMouseLeave={hide}>
        <h2>{VIEWS[view]} by bidder</h2>
        <Bars rows={per.map((p) => ({ k: p.v, label: names[p.v],
          parts: view === "total" ? [{ n: "Equipment", v: p.eq, c: PAL[0] }, { n: "Labour", v: p.lab, c: PAL[1] }]
            : view === "labour" ? [{ n: "Labour share", v: p.total ? (100 * p.lab) / p.total : 0, c: color(p.v) }]
            : [{ n: "Items left out", v: p.out, c: color(p.v) }] }))}
          fmt={view === "total" ? inr : view === "labour" ? (x: number) => `${x.toFixed(1)}%` : (x: number) => `${x}`}
          hidden={hidden && view !== "left_out"} onHover={show} />
        {view === "total" && <div className="legend" style={{ marginTop: 6 }}><span><i style={{ background: PAL[0] }} />Equipment</span><span><i style={{ background: PAL[1] }} />Labour</span></div>}
        <Tooltip />
      </div>
      <div className="card" style={{ position: "relative" }} onMouseLeave={hide}>
        <h2>Biggest price gaps per line <Tip t="Highest minus lowest quote for the same item, across the bidders in view." /></h2>
        {hidden ? <p className="note">Prices are hidden for your role.</p> :
          <Bars rows={spreads.map((s) => ({ k: s.code, label: `${s.code} ${s.desc}`, parts: [{ n: "Gap", v: s.spread, c: PAL[0] }],
            tip: `${s.code} ${s.desc}\nLowest ${s.lo.short} ${inr(s.lo.amount)} · highest ${s.hi.short} ${inr(s.hi.amount)}` }))} fmt={inr} onHover={show} />}
        <Tooltip />
      </div>
      <div className="card" style={{ position: "relative" }} onMouseLeave={hide}>
        <h2>Spec gaps by bidder <Tip t="From the latest spec compliance check: clauses failed, excluded, or never mentioned." /></h2>
        <Bars rows={sel.filter((v) => d.spec_summary[v]).map((v) => {
          const s = d.spec_summary[v]; return { k: v, label: names[v], parts: [{ n: "Fails", v: s.does_not_comply || 0, c: PAL[7] }, { n: "Excluded", v: s.excluded || 0, c: PAL[1] }, { n: "Silent", v: s.not_stated || 0, c: "#c2c7cf" }] };
        })} fmt={(x: number) => `${x}`} onHover={show} />
        <div className="legend" style={{ marginTop: 6 }}><span><i style={{ background: PAL[7] }} />Fails</span><span><i style={{ background: PAL[1] }} />Excluded</span><span><i style={{ background: "#c2c7cf" }} />Silent</span></div>
        <Tooltip />
      </div>
      <div className="card" style={{ position: "relative" }} onMouseLeave={hide}>
        <h2>When orders will really arrive <Tip t="Band = P10 to P90, dot = most likely (P50), red line = the date we need it." /></h2>
        <Ranges orders={d.orders || []} onHover={show} />
        <Tooltip />
      </div>
    </div>

    <div className="card dark row between" style={{ padding: "20px 22px" }}>
      <div><div style={{ color: "#9ba1aa", fontSize: 12, marginBottom: 4 }}>Next best move</div><div style={{ fontSize: 16, fontWeight: 600 }}>{cta.text}</div></div>
      <Link href={cta.go} className="btn light">{cta.label} →</Link>
    </div>
  </>);
}

function K({ l, n, d, t }: { l: string; n: any; d?: string; t: string }) {
  return <div className="card kpi"><div className="l">{l}<Tip t={t} /></div><div className="n">{n}</div>{d && <div className="d">{d}</div>}</div>;
}

// Horizontal bars (labels can be long): one row per category, stacked parts, hover for exact values.
function Bars({ rows, fmt, hidden, onHover }: { rows: { k: string; label: string; parts: { n: string; v: number; c: string }[]; tip?: string }[]; fmt: (x: number) => string; hidden?: boolean; onHover: (e: React.MouseEvent, t: string) => void }) {
  if (hidden) return <p className="note">Prices are hidden for your role.</p>;
  if (!rows.length) return <p className="note">Nothing in view. Change the filters.</p>;
  const max = Math.max(...rows.map((r) => r.parts.reduce((a, p) => a + p.v, 0)), 1);
  return (<div>{rows.map((r) => {
    const tot = r.parts.reduce((a, p) => a + p.v, 0);
    return (<div key={r.k} className="hbar" onMouseMove={(e) => onHover(e, r.tip || `${r.label}\n${r.parts.map((p) => `${p.n}: ${fmt(p.v)}`).join("\n")}`)}>
      <div className="hl" title={r.label}>{r.label}</div>
      <div className="ht"><div style={{ display: "flex", width: `${(100 * tot) / max}%`, gap: 2 }}>
        {r.parts.filter((p) => p.v > 0).map((p) => <div key={p.n} style={{ flex: p.v, background: p.c, height: 14, borderRadius: 4 }} />)}</div>
        <span className="hv">{fmt(tot)}</span></div>
    </div>);
  })}</div>);
}

function Ranges({ orders, onHover }: { orders: any[]; onHover: (e: React.MouseEvent, t: string) => void }) {
  if (!orders.length) return <p className="note">No forecast yet: Tracker runs it on its next wake-up.</p>;
  const ds = orders.flatMap((o) => [o.p10, o.p90, o.need_by]).map((x) => +new Date(x));
  const lo = Math.min(...ds) - 2 * 864e5, hi = Math.max(...ds) + 2 * 864e5;
  const X = (s: string) => `${(100 * (+new Date(s) - lo)) / (hi - lo)}%`;
  const f = (s: string) => new Date(s).toLocaleDateString("en-IN", { day: "numeric", month: "short" });
  return (<div>{orders.map((o) => (<div key={o.po_id} className="hbar" style={{ gridTemplateColumns: "170px 1fr 44px" }} onMouseMove={(e) => onHover(e, `${o.item}\nP10 ${f(o.p10)} · P50 ${f(o.p50)} · P90 ${f(o.p90)}\nneeded ${f(o.need_by)} · ${Math.round(o.p_late * 100)}% chance late`)}>
    <div className="hl" title={o.item}>{o.item.split(",")[0]}</div>
    <div className="ht" style={{ position: "relative", height: 22 }}>
      <div style={{ position: "absolute", top: 7, height: 8, left: X(o.p10), width: `calc(${X(o.p90)} - ${X(o.p10)})`, background: "#9dc8f7", borderRadius: 9 }} />
      <div style={{ position: "absolute", top: 5, width: 12, height: 12, marginLeft: -6, left: X(o.p50), background: "#257de0", borderRadius: 9, border: "2px solid #fff" }} />
      <div style={{ position: "absolute", top: 0, height: 22, width: 2, left: X(o.need_by), background: "#ec4647" }} />
    </div><span className="hv" style={{ color: o.p_late > 0.5 ? "var(--bad)" : undefined }}>{Math.round(o.p_late * 100)}%</span>
  </div>))}</div>);
}
