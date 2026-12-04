"use client";
import { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "@/lib/api";
import { act } from "@/lib/actions";

const LANES = ["conductor", "auditor", "tracker", "model", "llm", "human"];
const LANE_NAME: Record<string, string> = { conductor: "Conductor", auditor: "Auditor", tracker: "Tracker", model: "Trained models", llm: "LLM", human: "People" };
const LANE_COLOR: Record<string, string> = { conductor: "#9a9aa3", auditor: "#4f7cff", tracker: "#a978ff", model: "#2fb67c", llm: "#f2a33a", human: "#ef6b4a" };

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

  const decisions = spans.filter((s) => s.decision);
  const tokens = data.llm_calls.reduce((a: number, c: any) => a + (c.tokens_in || 0) + (c.tokens_out || 0), 0);
  const steps = job?.steps || [];

  return (<>
    <div className="row between"><div><h1>{job?.goal || "Run"}</h1>
      <p className="sub">{steps.length} steps · {spans.length} spans · {data.llm_calls.length} LLM calls · {tokens.toLocaleString()} tokens · {((t1 - t0) / 1000).toFixed(1)} s</p></div>
      <span className={`pill ${live ? "ok" : "demo"}`}>{live ? "live" : "not live"}</span></div>
    <div className="card" style={{ marginBottom: 14 }}>
      <h2>Swimlanes</h2>
      {LANES.filter((l) => spans.some((s) => s.lane === l) || l === "human").map((lane) => (
        <div key={lane} style={{ display: "grid", gridTemplateColumns: "130px 1fr", alignItems: "center", minHeight: 34, borderBottom: "1px solid #222228" }}>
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
                ⏸ waiting for a person: {steps.filter((s: any) => s.output?.needs_human).map((s: any) => s.skill_id.split(".")[1]).join(", ")}</div>)}
          </div></div>))}
      <p className="note">Click a bar. White outline = a decision was recorded.</p>
    </div>
    <div className="grid g2">
      <div className="card">
        <h2>{sel ? sel.name : "Who decided what"}</h2>
        {sel ? <Decision span={sel} /> : decisions.map((s) => (
          <div key={s.span_id} style={{ padding: "8px 0", borderBottom: "1px solid #222228", cursor: "pointer" }} onClick={() => setSel(s)}>
            <span style={{ color: LANE_COLOR[s.lane] }}>{LANE_NAME[s.lane]}</span> · <span className="mono">{s.name}</span><br />
            <span className="note">{summary(s.decision)}</span></div>))}
        {sel && <button className="btn ghost small" style={{ color: "#ddd", marginTop: 10 }} onClick={() => setSel(null)}>Back to all decisions</button>}
      </div>
      <div className="card">
        <h2>Steps</h2>
        <table><thead><tr><th>Step</th><th>Skill</th><th>Status</th><th className="num">Confidence</th></tr></thead>
          <tbody>{steps.map((s: any) => (<tr key={s.id}><td className="mono">{s.step_key}</td><td>{s.skill_id}</td>
            <td>{s.output?.needs_human ? <span className="pill human">needs a person</span> : s.status}</td>
            <td className="num">{s.output ? Number(s.output.confidence).toFixed(2) : "—"}</td></tr>))}</tbody></table>
        <h2 style={{ marginTop: 18 }}>LLM calls</h2>
        {data.llm_calls.length === 0 && <p className="note">None. Every score here came from a trained model or plain maths.</p>}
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
  return JSON.stringify(d).slice(0, 120);
}

function Decision({ span }: { span: any }) {
  const d = span.decision;
  if (!d) return <><p className="note">No decision on this span. It measured work only.</p><pre className="mono" style={{ whiteSpace: "pre-wrap" }}>{JSON.stringify(span.attrs, null, 2)}</pre></>;
  if (Array.isArray(d.options)) return (<>
    <p>{d.question}</p>
    {d.options.map((o: any) => (<div key={o.action} style={{ marginBottom: 6 }}>
      <div className="row between"><span>{o.action === d.chosen ? "▶ " : ""}{act(o.action)}{o.needs_human ? " · needs a person" : ""}</span><span className="mono">{Math.round(o.probability * 100)}%</span></div>
      <div className="bar" style={{ background: "#26262c" }}><i style={{ width: `${o.probability * 100}%`, background: o.action === d.chosen ? "#a978ff" : "#55555f" }} /></div></div>))}
    <p className="note">Rule-based baseline would choose: <b>{act(d.rule_based)}</b>. PPO policy, trained in simulation.</p></>);
  if (d.signal_types) return (<>
    <p>{d.question}</p>
    <p>Probability not independent: <b>{(d.probability_not_independent * 100).toFixed(1)}%</b></p>
    <p>Signal types agreeing: {d.signal_types.length ? d.signal_types.join(", ") : "none"}</p>
    <p className="note">Rule: {d.rule}</p>
    <p><b>{d.flagged ? "Flagged → route to compliance" : "Not flagged"}</b></p></>);
  return <pre className="mono" style={{ whiteSpace: "pre-wrap" }}>{JSON.stringify(d, null, 2)}</pre>;
}
