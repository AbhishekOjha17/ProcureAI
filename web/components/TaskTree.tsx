"use client";
// Live tree of what is running right now: job → each agent step → the work inside it (models, LLM, decisions).
// Polls the job every 0.8 s, so a long run shows steady progress instead of a spinner.
import Link from "next/link";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { agentOf, colorOf } from "@/lib/agents";

const ICON: Record<string, string> = { done: "✓", failed: "✗", waiting_human: "⏸", needs_human: "⏸", ready: "○", queued: "○", running: "", blocked: "○" };
const LANE: Record<string, string> = { model: "trained model", llm: "LLM", human: "waiting for a person" };

export default function TaskTree({ jobId, title, onDone }: { jobId: string; title?: string; onDone?: (j: any) => void }) {
  const [job, setJob] = useState<any>(null);
  const [spans, setSpans] = useState<any[]>([]);
  useEffect(() => {
    let stop = false, finished = false;
    const tick = async () => {
      try {
        const [j, s] = await Promise.all([api(`jobs/${jobId}`), api(`jobs/${jobId}/spans`)]);
        if (stop) return;
        setJob(j); setSpans(s.spans || []);
        if (!["queued", "running"].includes(j.status) && !finished) { finished = true; onDone?.(j); return; }
      } catch {}
      if (!stop) setTimeout(tick, 800);
    };
    tick();
    return () => { stop = true; };
  }, [jobId]);  // eslint-disable-line react-hooks/exhaustive-deps
  if (!job) return <div className="tree card"><span className="spin" /> Starting…</div>;
  const steps = [...(job.steps || [])].sort((a, b) => a.step_key.localeCompare(b.step_key, undefined, { numeric: true }));
  const done = steps.filter((s) => s.status === "done").length;
  const t0 = new Date(job.created_at).getTime();
  return (<div className="tree card">
    <div className="row between"><b><span className={job.status === "running" || job.status === "queued" ? "spin" : "ok-dot"} />{title || job.goal}</b>
      <span className="note">{done}/{steps.length} steps · {((Date.now() - t0) / 1000).toFixed(0)} s · <Link href={`/anatomy/${jobId}`}>details</Link></span></div>
    <div className="bar" style={{ margin: "8px 0 6px" }}><i style={{ width: `${steps.length ? (100 * done) / steps.length : 5}%` }} /></div>
    <ul>{steps.map((s) => {
      const kids = spans.filter((sp) => sp.step_id === s.id && sp.lane !== agentOf(s.skill_id));
      const running = s.status === "running";
      return (<li key={s.id}>
        <span className="node">{running ? <span className="spin" /> : <span className="ic">{ICON[s.status] ?? "○"}</span>}
          <span className="dot" style={{ background: colorOf(s.skill_id) }} /><b style={{ textTransform: "capitalize" }}>{agentOf(s.skill_id)}</b>
          <span className="mono">{s.skill_id.split(".").slice(1).join(".")}</span>
          {s.status === "ready" && <span className="note">waiting for earlier steps</span>}</span>
        {kids.length > 0 && <ul>{kids.slice(-4).map((k) => (<li key={k.span_id}><span className="node">
          {k.ended_at ? <span className="ic">✓</span> : <span className="spin" />}<span className="note">{LANE[k.lane] || k.lane}</span> {k.name.replaceAll("_", " ")}</span></li>))}</ul>}
      </li>);
    })}</ul>
  </div>);
}
