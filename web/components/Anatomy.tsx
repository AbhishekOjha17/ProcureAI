"use client";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Pause, Play, RotateCcw } from "lucide-react";
import { api } from "@/lib/api";
import { act } from "@/lib/actions";
import { AGENTS } from "@/lib/agents";
import Tip from "./Tip";

const LANES = ["conductor", "scout", "auditor", "tracker", "receiver", "herald", "model", "llm", "human"];
const LANE_NAME: Record<string, string> = { conductor: "Conductor", scout: "Scout", auditor: "Auditor", tracker: "Tracker", receiver: "Receiver",
  herald: "Herald", model: "Trained models", llm: "LLM", human: "People" };
const LANE_COLOR: Record<string, string> = { ...Object.fromEntries(Object.entries(AGENTS).map(([k, v]) => [k, v.color])), model: "#2fb67c", llm: "#f2a33a", human: "#ef6b4a" };
// Groq list prices, USD per 1M tokens (pricing page, 1 Dec 2026). Same numbers as the backend config; nothing is billed on the free tier.
const PRICE: Record<string, [number, number]> = { "120b": [0.33, 0.71], "20b": [0.17, 0.36] };
const ifPaid = (calls: any[]) => calls.reduce((a, c) => { const k = /120b/.test(c.model || "") ? "120b" : /20b/.test(c.model || "") ? "20b" : null;
  return k ? a + (c.tokens_in * PRICE[k][0] + c.tokens_out * PRICE[k][1]) / 1e6 : a; }, 0);

export default function Anatomy({ jobId }: { jobId: string }) {
  const [job, setJob] = useState<any>(null);
  const [data, setData] = useState<any>({ spans: [], llm_calls: [] });
  const [sel, setSel] = useState<any>(null);
  const [live, setLive] = useState(false);
  // replay: a cursor (seconds from the start) that plays the run back like a video; null = show everything
  const [cursor, setCursor] = useState<number | null>(null);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(1);

  const load = useCallback(async () => {
    const [j, s] = await Promise.all([api(`jobs/${jobId}`), api(`jobs/${jobId}/spans`)]);
    setJob(j); setData(s);
  }, [jobId]);

  useEffect(() => {
    load();
    const es = new EventSource(`/api/proxy/events/stream?job=${jobId}`);
    es.onopen = () => setLive(true);
    es.onerror = () => setLive(false);
    let t: any;
    const refresh = () => { clearTimeout(t); t = setTimeout(load, 300); };
    ["span_end", "step_done", "approval_approved", "approval_rejected"].forEach((e) => es.addEventListener(e, refresh));
    return () => { es.close(); clearTimeout(t); };
  }, [jobId, load]);

  const spans = data.spans as any[];
  const { t0, t1 } = useMemo(() => {
    if (!spans.length) return { t0: 0, t1: 1 };
    const s = spans.map((x) => +new Date(x.started_at)); const e = spans.map((x) => +new Date(x.ended_at || x.started_at));
    return { t0: Math.min(...s), t1: Math.max(...e, Math.min(...s) + 1) };
  }, [spans]);
  useEffect(() => {
    if (!playing) return;
    const T = Math.max((t1 - t0) / 1000, 0.001);
    let last = performance.now(), raf = 0;
    const tick = (now: number) => {
      const dt = ((now - last) / 1000) * speed; last = now;
      setCursor((c) => Math.min((c ?? 0) + dt, T));
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [playing, speed, t0, t1]);
  useEffect(() => { if (playing && cursor != null && cursor >= (t1 - t0) / 1000) setPlaying(false); }, [cursor, playing, t0, t1]);
  const X = (d: string) => ((+new Date(d) - t0) / (t1 - t0)) * 100;

  if (!job) return <p className="note">Loading…</p>;
  const decisions = spans.filter((s) => s.decision);
  const tokens = data.llm_calls.reduce((a: number, c: any) => a + (c.tokens_in || 0) + (c.tokens_out || 0), 0);
  const steps = job?.steps || [];

  const who = job?.principal?.id || "";
  const starter = who.startsWith("agent:") ? `${who.slice(6)} (on its own)` : job?.principal?.kind === "system" ? "an event" : job?.principal?.name || "a person";
  const order: string[] = [];
  for (const sp of [...spans].sort((a, b) => +new Date(a.started_at) - +new Date(b.started_at))) if (!order.includes(sp.lane)) order.push(sp.lane);
  const busy: Record<string, number> = {};
  for (const sp of spans) busy[sp.lane] = (busy[sp.lane] || 0) + Math.max(0, +new Date(sp.ended_at || sp.started_at) - +new Date(sp.started_at));
  const busyTot = Object.values(busy).reduce((a, b) => a + b, 0) || 1;
  const total = Math.max((t1 - t0) / 1000, 0.001);
  const cut = cursor == null ? null : t0 + cursor * 1000;
  const shown = cut == null ? decisions : decisions.filter((x) => +new Date(x.ended_at || x.started_at) <= cut);
  const nowSpan = cut == null ? null : [...spans].filter((x) => +new Date(x.started_at) <= cut).sort((a, b) => +new Date(b.started_at) - +new Date(a.started_at))[0];
  const stepS = [0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600].find((v) => total / v <= 6) || 600;
  const ticks = Array.from({ length: Math.floor(total / stepS) + 1 }, (_, i) => i * stepS).filter((t) => t <= total);
  return (<>
    <Link href="/anatomy" className="note" style={{ display: "inline-block", marginBottom: 10 }}>All runs</Link>
    <div className="row between" style={{ marginBottom: 24 }}><div><h1>{job?.goal || "Run"}</h1>
      <div className="sub" style={{ margin: 0 }}>Started by {starter}{job?.created_at ? `, ${new Date(job.created_at).toLocaleString()}` : ""}</div></div>
      <span className="row" style={{ gap: 8, fontSize: 13, fontWeight: 500, color: live ? "var(--good)" : "var(--muted)" }}><span style={{ width: 8, height: 8, borderRadius: 9, background: live ? "var(--good)" : "#c2c7cf" }} />{live ? "Live" : "Not live"}</span></div>
    <div className="grid g6 mb">
      {[["Time", `${((t1 - t0) / 1000).toFixed(1)} s`], ["Steps", steps.length], ["Decisions", decisions.length], ["LLM calls", data.llm_calls.length],
        ["Tokens", tokens.toLocaleString()], ["Cost", "$0"]].map(([l, n], i) => (
        <div key={l as string} className={`card kpi ${i === 0 ? "dark" : ""}`}><div className="l" style={i === 0 ? { color: "#9ba1aa" } : undefined}>{l}</div><div className="n">{n}</div>
          {l === "Cost" && <div className="d">${ifPaid(data.llm_calls).toFixed(4)} if paid</div>}</div>))}
    </div>
    <div className="card mb">
      <div className="row between"><h2 style={{ margin: 0 }}>Hand-offs <Tip t="Order in which agents, models, the LLM and people took part. Bar = share of busy time." /></h2></div>
      <div className="row" style={{ marginTop: 14, gap: 10 }}>{order.map((l, i) => (<span key={l} className="row" style={{ gap: 10 }}>
        {i > 0 && <span style={{ width: 22, height: 1, background: "#c2c7cf", display: "inline-block" }} />}
        <span className="row" style={{ gap: 7, fontWeight: 500 }}><span style={{ width: 10, height: 10, borderRadius: 3, background: LANE_COLOR[l] }} />{LANE_NAME[l] || l}</span></span>))}</div>
      <div style={{ display: "flex", height: 10, borderRadius: 9, overflow: "hidden", marginTop: 16, gap: 2 }}>
        {order.map((l) => <div key={l} title={`${LANE_NAME[l] || l}: ${Math.round((100 * (busy[l] || 0)) / busyTot)}%`} style={{ width: `${(100 * (busy[l] || 0)) / busyTot}%`, background: LANE_COLOR[l] }} />)}</div>
    </div>
    <div className="card dark mb">
      <div className="row between" style={{ marginBottom: 10 }}><h2 style={{ margin: 0 }}>Swimlanes <Tip t="Each bar is one piece of work. Hover for its name and time, click to see the decision. A white outline means a decision was recorded. Replay plays the run back in time." /></h2>
        <div className="row" style={{ gap: 8 }}>
          <button type="button" className="btn small light" onClick={() => { if (cursor == null || cursor >= total) setCursor(0); setPlaying(!playing || cursor == null || cursor >= total); }}>
            {playing ? <Pause size={13} /> : <Play size={13} />}{playing ? "Pause" : cursor == null || cursor >= total ? "Replay" : "Play"}</button>
          {cursor != null && <button type="button" className="btn small" style={{ background: "transparent", borderColor: "#3a3d44" }} onClick={() => { setPlaying(false); setCursor(null); }}><RotateCcw size={13} />Show all</button>}
          <select aria-label="Replay speed" value={speed} onChange={(e) => setSpeed(Number(e.target.value))} style={{ width: "auto", padding: "4px 8px", fontSize: 12.5, background: "var(--dark-2)", color: "#fff", borderColor: "var(--dark-line)" }}>
            {[0.5, 1, 2, 5, 20].map((v) => <option key={v} value={v}>{v}×</option>)}</select>
        </div></div>
      <div style={{ display: "grid", gridTemplateColumns: "150px 1fr", alignItems: "center", gap: 0, marginBottom: 8 }}>
        <span className="mono" style={{ color: cursor == null ? "var(--dark-muted)" : "#fff", fontSize: 13 }}>{cursor == null ? `${spans.length} pieces` : `+${fmtS(cursor)}`}</span>
        <input type="range" aria-label="Replay position" min={0} max={total} step={total / 400} value={cursor ?? total}
          onChange={(e) => { setPlaying(false); setCursor(Number(e.target.value)); }} style={{ width: "100%", padding: 0, border: 0, accentColor: "#fff", background: "transparent" }} />
      </div>
      {nowSpan && (<div className="row" style={{ gap: 10, margin: "0 0 10px 150px", fontSize: 13, flexWrap: "nowrap", minHeight: 22 }}>
        <span style={{ width: 8, height: 8, borderRadius: 9, background: LANE_COLOR[nowSpan.lane], flex: "none" }} />
        <b style={{ color: LANE_COLOR[nowSpan.lane], whiteSpace: "nowrap" }}>{LANE_NAME[nowSpan.lane]}</b>
        <span className="mono" style={{ color: "#c7cad1", whiteSpace: "nowrap" }}>{nowSpan.name}</span>
        {nowSpan.decision && +new Date(nowSpan.ended_at || nowSpan.started_at) <= cut! && <span style={{ color: "#fff", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{summary(nowSpan.decision)}</span>}
      </div>)}
      <div style={{ display: "grid", gridTemplateColumns: "150px 1fr", marginBottom: 4 }}><span />
        <div style={{ position: "relative", height: 20 }}>{ticks.map((t) => (<span key={t} className="mono" style={{ position: "absolute", left: `${(100 * t) / total}%`, transform: t === 0 ? "none" : "translateX(-50%)", fontSize: 11, color: "var(--dark-muted)" }}>{fmtS(t)}</span>))}</div></div>
      {LANES.filter((l) => spans.some((s) => s.lane === l) || l === "human").map((lane) => { const mine = spans.filter((s) => s.lane === lane);
        return (<div key={lane} style={{ display: "grid", gridTemplateColumns: "150px 1fr", alignItems: "center", minHeight: 44, borderTop: "1px solid var(--dark-line)" }}>
          <div className="row" style={{ gap: 8, flexWrap: "nowrap" }}><span style={{ width: 9, height: 9, borderRadius: 3, background: LANE_COLOR[lane], flex: "none" }} /><span style={{ fontWeight: 600 }}>{LANE_NAME[lane]}</span>
            {mine.length > 0 && <span className="mono" style={{ color: "var(--dark-muted)", fontSize: 11.5 }}>{mine.length}</span>}</div>
          <div style={{ position: "relative", height: 34, backgroundImage: `repeating-linear-gradient(to right, var(--dark-line) 0 1px, transparent 1px ${(100 * stepS) / total}%)` }}>
            {cut != null && <div style={{ position: "absolute", left: `${(100 * cursor!) / total}%`, top: 0, bottom: 0, width: 2, background: "#fff", zIndex: 2 }} />}
            {mine.filter((sp) => cut == null || +new Date(sp.started_at) <= cut).map((sp) => {
              const endIso = cut != null && +new Date(sp.ended_at || sp.started_at) > cut ? new Date(cut).toISOString() : (sp.ended_at || sp.started_at);
              const left = X(sp.started_at); const w = Math.max(X(endIso) - left, 0.6);
              const dur = (+new Date(sp.ended_at || sp.started_at) - +new Date(sp.started_at)) / 1000;
              return <button key={sp.span_id} type="button" onClick={() => setSel(sp)} title={`${sp.name}\n${fmtS((+new Date(sp.started_at) - t0) / 1000)} to ${fmtS((+new Date(sp.ended_at || sp.started_at) - t0) / 1000)} (${dur.toFixed(2)} s)`}
                style={{ position: "absolute", left: `${left}%`, width: `${w}%`, top: 7, height: 20, borderRadius: 5, cursor: "pointer", border: 0, padding: "0 6px", overflow: "hidden",
                  background: LANE_COLOR[lane], opacity: sel && sel.span_id !== sp.span_id ? 0.45 : 0.95, outline: sp.decision ? "2px solid #fff" : "none", outlineOffset: -1,
                  color: "#111216", fontSize: 11, fontWeight: 600, textAlign: "left", whiteSpace: "nowrap", textOverflow: "ellipsis" }}>{w > 9 ? sp.name.split(".").pop() : ""}</button>;
            })}
            {lane === "human" && (cursor == null || cursor >= total) && steps.some((x: any) => x.output?.needs_human) && (
              <div style={{ position: "absolute", right: 0, top: 9, fontSize: 12.5, color: LANE_COLOR.human }}>
                Waiting for a person: {steps.filter((x: any) => x.output?.needs_human).map((x: any) => x.skill_id.split(".")[1]).join(", ")}</div>)}
          </div></div>); })}
    </div>
    <div className="grid g2">
      <div className="card">
        <div className="row between" style={{ marginBottom: 6 }}><h2 style={{ margin: 0 }}>{sel ? sel.name : "Who decided what"}</h2>
          {sel && <button className="btn ghost small" onClick={() => setSel(null)}>All decisions</button>}</div>
        {sel ? <Decision span={sel} /> : shown.length === 0 ? <p className="note">{cut != null ? "No decisions yet at this point of the replay." : "No decisions recorded in this run."}</p> : (
          <ol className="timeline" style={{ marginTop: 10 }}>{shown.map((sp) => (<li key={sp.span_id} onClick={() => setSel(sp)} style={{ cursor: "pointer", gridTemplateColumns: "56px 22px minmax(0, 1fr)" }}>
            <time style={{ fontSize: 12.5, color: "var(--muted)" }}>+{fmtS((+new Date(sp.started_at) - t0) / 1000)}</time><span className="spine" aria-hidden="true" />
            <span><span style={{ color: LANE_COLOR[sp.lane], fontWeight: 600 }}>{LANE_NAME[sp.lane]}</span> <span className="mono" style={{ marginLeft: 6, color: "var(--muted)" }}>{sp.name}</span>
              <span className="why" style={{ color: "var(--ink)", fontSize: 13.5 }}>{summary(sp.decision)}</span></span></li>))}</ol>)}
      </div>
      <div className="card">
        <h2>Steps</h2>
        <table><thead><tr><th>Step</th><th>Skill</th><th>Status</th><th>Confidence</th></tr></thead>
          <tbody>{steps.map((x: any) => { const conf = x.output ? Number(x.output.confidence) : null;
            return (<tr key={x.id}><td className="mono">{x.step_key}</td><td>{x.skill_id}</td>
            <td>{x.output?.needs_human ? <span className="pill human">Needs a person</span> : <span style={{ color: x.status === "done" ? "var(--good)" : x.status === "failed" ? "var(--bad)" : undefined, fontWeight: 500 }}>{x.status}</span>}</td>
            <td style={{ minWidth: 120 }}>{conf == null ? "—" : <div className="row" style={{ gap: 8, flexWrap: "nowrap" }}><div className="bar" style={{ flex: 1 }}><i style={{ width: `${conf * 100}%`, background: conf >= 0.8 ? "var(--good)" : conf >= 0.6 ? "var(--warn)" : "var(--bad)" }} /></div><span className="mono">{conf.toFixed(2)}</span></div>}</td></tr>); })}</tbody></table>
        <h2 style={{ marginTop: 26 }}>LLM calls</h2>
        {data.llm_calls.length === 0 ? <p className="note">None: trained models and plain maths only.</p> : (
          <table><thead><tr><th>Task</th><th>Model</th><th className="num">Tokens</th><th className="num">Time</th></tr></thead>
            <tbody>{data.llm_calls.map((c: any, i: number) => (<tr key={i}><td className="mono">{c.task}</td>
              <td>{c.provider}{c.model ? <div className="note mono">{c.model}</div> : null}{c.cache_hit && <div style={{ color: "var(--good)", fontSize: 12.5 }}>from cache</div>}</td>
              <td className="num">{(c.tokens_in + c.tokens_out).toLocaleString()}</td><td className="num">{c.latency_ms} ms</td></tr>))}</tbody></table>)}
      </div>
    </div></>);
}

const fmtS = (x: number) => x >= 60 ? `${Math.floor(x / 60)}m ${Math.round(x % 60)}s` : x >= 10 ? `${Math.round(x)}s` : `${x.toFixed(1)}s`;

function summary(d: any): string {
  if (!d) return "";
  if (d.question) return `${d.question} → ${d.flagged !== undefined ? (d.flagged ? "flag" : "no flag") : act(d.chosen)}`;
  if (d.leader) return `Leader ${d.leader} (${Math.round(d.p_win_leader * 100)}%), ask about ${d.best_question ?? "nothing"}`;
  if (d.flagged && d.pairs_checked) return `Checked ${d.pairs_checked} pairs; flagged ${d.flagged.length ? d.flagged.join(", ") : "none"}`;
  if (d.chosen === "levelled") return `Levelled all bids; ${d.exclusions} excluded item${d.exclusions === 1 ? "" : "s"} turned into price ranges`;
  if (d.chosen) return `Chose ${act(d.chosen)}${d.rule_based ? ` (rules would say ${act(d.rule_based)})` : ""}`;
  if (d.gaps !== undefined && d.clauses !== undefined) return `${d.clauses} clauses checked; ${d.gaps} gap${d.gaps === 1 ? "" : "s"} across the bids`;
  if (d.sent_to_llm !== undefined) return `${d.clauses} clauses × ${d.bids} bids by code; ${d.sent_to_llm} sent to the LLM`;
  if (d.project_days !== undefined) return `Project ${d.project_days} days; most critical: ${d.most_critical ?? "none"}`;
  if (d.critical_path) return `Critical path ${d.critical_path.join(" → ")}; ${d.risky_orders} order(s) would delay the end`;
  if (d.likely_late !== undefined) return `${d.orders} orders forecast (${d.samples?.toLocaleString?.() ?? ""} draws each); ${d.likely_late} likely late`;
  if (d.late_orders !== undefined) return `${d.orders} orders forecast; ${d.late_orders} likely late`;
  if (d.red_flags !== undefined) return `${d.vendors} bidders searched; ${d.red_flags} red flag${d.red_flags === 1 ? "" : "s"}`;
  if (d.found !== undefined) return `${d.found} vendor lead${d.found === 1 ? "" : "s"} found`;
  if (d.options !== undefined) return `${d.options} alternative${d.options === 1 ? "" : "s"} found`;
  if (d.exit_code !== undefined) return `Script ran on ${d.rows} rows in ${d.attempts} attempt${d.attempts === 1 ? "" : "s"} (exit ${d.exit_code})`;
  if (d.claimed !== undefined) return `Vendor claims ${d.claimed}%; ${d.index} index moved ${d.index_pct}%`;
  return JSON.stringify(d).slice(0, 120);
}

function Decision({ span }: { span: any }) {
  const d = span.decision;
  if (!d) return <><p className="note">No decision on this span. It measured work only.</p><pre className="mono" style={{ whiteSpace: "pre-wrap" }}>{JSON.stringify(span.attrs, null, 2)}</pre></>;
  if (Array.isArray(d.options)) return (<>
    <p>{d.question}</p>
    {d.options.map((o: any) => (<div key={o.action} style={{ marginBottom: 6 }}>
      <div className="row between"><span style={{ fontWeight: o.action === d.chosen ? 600 : 400 }}>{act(o.action)}{o.needs_human ? ", needs a person" : ""}</span><span className="mono">{Math.round(o.probability * 100)}%</span></div>
      <div className="bar"><i style={{ width: `${o.probability * 100}%`, background: o.action === d.chosen ? "var(--accent)" : "#c2c7cf" }} /></div></div>))}
    <p className="note">Rule-based baseline would choose: <b>{act(d.rule_based)}</b>. PPO policy, trained in simulation.</p></>);
  if (d.signal_types) return (<>
    <p>{d.question}</p>
    <p>Probability not independent: <b>{(d.probability_not_independent * 100).toFixed(1)}%</b></p>
    <p>Signal types agreeing: {d.signal_types.length ? d.signal_types.join(", ") : "none"}</p>
    <p className="note">Rule: {d.rule}</p>
    <p><b>{d.flagged ? "Flagged → route to compliance" : "Not flagged"}</b></p></>);
  return <pre className="mono" style={{ whiteSpace: "pre-wrap" }}>{JSON.stringify(d, null, 2)}</pre>;
}
