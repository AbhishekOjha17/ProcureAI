"use client";
// Read every page of a PDF: Scout splits it into page images in the E2B sandbox, Gemini reads each page,
// and the notes are merged into one answer with page citations. Pages tick off live while it runs.
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import Gate from "./Gate";

export default function PageReader({ documentId, filename }: { documentId: string; filename?: string }) {
  const [job, setJob] = useState<string | null>(null);
  const [spans, setSpans] = useState<any[]>([]);
  const [res, setRes] = useState<any>(null);
  const [status, setStatus] = useState("");
  const [err, setErr] = useState("");
  const timer = useRef<any>(null);
  useEffect(() => () => clearInterval(timer.current), []);

  async function start() {
    setErr(""); setRes(null); setSpans([]); setStatus("queued");
    try {
      const { job_id } = await api("jobs", { json: { template: "single", args: { skill: "scout.read_pages", input: { document_id: documentId } } } });
      setJob(job_id);
      clearInterval(timer.current);
      timer.current = setInterval(() => poll(job_id), 1500);
    } catch (e: any) { setErr(e.message); setStatus(""); }
  }
  async function poll(id: string) {
    try {
      const [s, j] = await Promise.all([api(`jobs/${id}/spans`), api(`jobs/${id}`)]);
      setSpans(s.spans || []); setStatus(j.status);
      if (!["queued", "running"].includes(j.status)) {
        clearInterval(timer.current);
        const st = (j.steps || [])[0];
        if (st?.output) setRes(st.output); else setErr(st?.error || `stopped: ${j.status}`);
      }
    } catch (e: any) { clearInterval(timer.current); setErr(e.message); }
  }

  const split = spans.find((s) => s.name === "split into pages" && s.ended_at);
  const total = split ? parseInt(String(split.decision?.chosen || "0"), 10) : 0;
  const done = spans.filter((s) => /^page \d+$/.test(s.name) && s.ended_at).sort((a, b) => parseInt(a.name.slice(5)) - parseInt(b.name.slice(5)));
  const r = res?.result;
  const running = status === "queued" || status === "running";

  return (<div style={{ marginTop: 10 }}>
    <Gate skill="scout.read_pages"><button type="button" className="btn small" onClick={start} disabled={running}>
      {running ? "Reading pages…" : "Read every page (sandbox + vision)"}</button></Gate>
    {err && <p className="err">{err}</p>}
    {job && (<div className="callout info" style={{ marginTop: 10 }}>
      <div className="row between"><b>{filename || "Document"}</b><Link className="note" href={`/anatomy/${job}`}>Watch in Anatomy →</Link></div>
      <div className="note" style={{ marginTop: 4 }}>
        {!split ? "Splitting the PDF into page images…" : `${total} page(s), rendered in ${split.attrs?.rendered_in || split.decision?.where || "the sandbox"}`}</div>
      <div style={{ marginTop: 8 }}>
        {done.map((s) => (<div key={s.span_id} className="row" style={{ gap: 8, padding: "4px 0", alignItems: "flex-start", flexWrap: "nowrap" }}>
          <span style={{ color: s.status === "error" ? "var(--bad)" : "var(--good)", width: 14 }}>{s.status === "error" ? "✗" : "✓"}</span>
          <span style={{ minWidth: 54, fontWeight: 600 }}>{s.name.replace("page", "Page")}</span>
          <span className="note" style={{ minWidth: 0 }}>{s.decision?.chosen}{s.decision?.facts ? ` (${s.decision.facts} facts)` : ""}</span>
        </div>))}
        {running && split && done.length < total && <div className="note" style={{ padding: "4px 0 4px 22px" }}>Page {done.length + 1} … reading</div>}
      </div>
      {r && (<>
        {r.answer ? <div style={{ marginTop: 10, whiteSpace: "pre-wrap", lineHeight: 1.5 }}>{r.answer}</div>
          : <p className="err" style={{ marginTop: 10 }}>{res.reason || "No answer."}</p>}
        {r.read_with && <div className="note" style={{ marginTop: 6 }}>Read with {r.read_with}.</div>}
        {r.sandbox_log?.length > 0 && <details style={{ marginTop: 8 }}><summary className="note">Sandbox log ({r.sandbox_log.length} lines)</summary>
          <div className="mono" style={{ fontSize: 11.5, marginTop: 4 }}>{r.sandbox_log.map((l: string, i: number) => <div key={i}>{l}</div>)}</div></details>}
      </>)}
      {!r && res?.reason && <p className="err">{res.reason}</p>}
    </div>)}
  </div>);
}
