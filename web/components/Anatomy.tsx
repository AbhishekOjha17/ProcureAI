"use client";
import { useCallback, useEffect, useMemo, useState } from "react";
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
  return (<>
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
      <h2>Swimlanes <Tip t="Each bar is one piece of work. Click it to see the decision. White outline = a decision was recorded." /></h2>
      {LANES.filter((l) => spans.some((s) => s.lane === l) || l === "human").map((lane) => (
        <div key={lane} style={{ display: "grid", gridTemplateColumns: "140px 1fr", alignItems: "center", minHeight: 40, borderBottom: "1px solid var(--dark-line)" }}>
          <div style={{ color: LANE_COLOR[lane], fontWeight: 600 }}>{LANE_NAME[lane]}</div>
          <div style={{ position: "relative", height: 30 }}>
            {spans.filter((s) => s.lane === lane).map((s) => {
              const left = X(s.started_at); const w = Math.max(X(s.ended_at || s.started_at) - left, 0.6);
              return <div key={s.span_id} onClick={() => setSel(s)} title={s.name}
                style={{ position: "absolute", left: `${left}%`, width: `${w}%`, top: 6, height: 18, borderRadius: 4, cursor: "pointer",
                  background: LANE_COLOR[lane], opacity: sel?.span_id === s.span_id ? 1 : 0.75, outline: s.decision ? "2px solid #fff" : "none" }} />;
            })}
            {lane === "human" && steps.some((s: any) => s.output?.needs_human) && (
              <div style={{ position: "absolute", right: 0, top: 6, fontSize: 12.5, color: LANE_COLOR.human }}>
                Waiting for a person: {steps.filter((s: any) => s.output?.needs_human).map((s: any) => s.skill_id.split(".")[1]).join(", ")}</div>)}
          </div></div>))}
    </div>
    <div className="grid g2">
      <div className="card">
        <h2>{sel ? sel.name : "Who decided what"}</h2>
        {sel ? <Decision span={sel} /> : decisions.map((s) => (
          <div key={s.span_id} style={{ padding: "12px 0", borderBottom: "1px solid var(--line)", cursor: "pointer" }} onClick={() => setSel(s)}>
            <span style={{ color: LANE_COLOR[s.lane], fontWeight: 600 }}>{LANE_NAME[s.lane]}</span> <span className="mono" style={{ marginLeft: 6 }}>{s.name}</span><br />
            <span className="note">{summary(s.decision)}</span></div>))}
        {sel && <button className="btn ghost small" style={{ marginTop: 14 }} onClick={() => setSel(null)}>Back to all decisions</button>}
      </div>
      <div className="card">
        <h2>Steps</h2>
        <table><thead><tr><th>Step</th><th>Skill</th><th>Status</th><th className="num">Confidence</th></tr></thead>
          <tbody>{steps.map((s: any) => (<tr key={s.id}><td className="mono">{s.step_key}</td><td>{s.skill_id}</td>
            <td>{s.output?.needs_human ? <span className="pill human">Needs a person</span> : s.status}</td>
            <td className="num">{s.output ? Number(s.output.confidence).toFixed(2) : "—"}</td></tr>))}</tbody></table>
        <h2 style={{ marginTop: 18 }}>LLM calls</h2>
        {data.llm_calls.length === 0 && <p className="note">None: trained models and plain maths only.</p>}
        <table><tbody>{data.llm_calls.map((c: any, i: number) => (<tr key={i}><td className="mono">{c.task}</td><td>{c.provider}{c.cache_hit ? " (cache)" : ""}</td>
          <td className="num">{(c.tokens_in + c.tokens_out).toLocaleString()} tok</td><td className="num">{c.latency_ms} ms</td></tr>))}</tbody></table>
      </div>
    </div></>);
}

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
