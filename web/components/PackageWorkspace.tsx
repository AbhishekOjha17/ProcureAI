"use client";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { api, inr, waitForJob } from "@/lib/api";
import CartelLens from "./CartelLens";
import OneQuestion from "./OneQuestion";
import Leveling from "./Leveling";

export default function PackageWorkspace({ id }: { id: string }) {
  const [pkg, setPkg] = useState<any>(null);
  const [latest, setLatest] = useState<any>({ results: {}, approvals: [] });
  const [tab, setTab] = useState<"cartel" | "question" | "level">("cartel");
  const [busy, setBusy] = useState("");
  const [jobId, setJobId] = useState<string | null>(null);
  const [err, setErr] = useState("");

  const load = useCallback(async () => {
    const [p, l] = await Promise.all([api(`packages/${id}`), api(`packages/${id}/latest`)]);
    setPkg(p); setLatest(l);
    const anyJob = Object.values<any>(l.results)[0]?.job_id; if (anyJob) setJobId(anyJob);
  }, [id]);
  useEffect(() => { load().catch((e) => setErr(e.message)); }, [load]);

  async function runChecks() {
    setBusy("Running Auditor: leveling, Cartel Lens, One Question…"); setErr("");
    try {
      const { job_id } = await api("jobs", { json: { template: "check_bids", args: { package_id: id } } });
      setJobId(job_id); await waitForJob(job_id); await load();
    } catch (e: any) { setErr(e.message); } finally { setBusy(""); }
  }

  if (!pkg) return <p className="note">{err || "Loading…"}</p>;
  const r = latest.results;
  return (<>
    <div className="row between">
      <div><h1>{pkg.name}</h1><p className="sub">{pkg.bids.length} bids · need by {pkg.need_by} · estimate {inr(pkg.estimate_inr)}</p></div>
      <div className="row">
        {jobId && <Link className="btn ghost" href={`/anatomy/${jobId}`}>See how agents decided →</Link>}
        <button className="btn" onClick={runChecks} disabled={!!busy}>{busy ? "Running…" : "Run checks"}</button>
      </div>
    </div>
    {busy && <p className="callout info">{busy}</p>}
    {err && <p className="err">{err}</p>}
    <div className="grid g4" style={{ marginBottom: 6 }}>
      {pkg.bids.map((b: any) => (<div key={b.id} className="card"><div className="row between"><b>Bid {b.short}</b>
        <a className="note" href={`/api/proxy/documents/${b.document_id}/pdf`} target="_blank">PDF</a></div>
        <div className="note">{b.vendor}</div><div style={{ fontSize: 20, fontWeight: 700 }}>{b.total == null ? <span className="note">{b.hidden_reason}</span> : inr(b.total)}</div></div>))}
    </div>
    <div className="tabs">
      <button className={tab === "cartel" ? "on" : ""} onClick={() => setTab("cartel")}>Cartel Lens</button>
      <button className={tab === "question" ? "on" : ""} onClick={() => setTab("question")}>One Question</button>
      <button className={tab === "level" ? "on" : ""} onClick={() => setTab("level")}>Leveling</button>
    </div>
    {!Object.keys(r).length && !busy && <div className="card"><p>No checks have run on this package yet.</p><button className="btn" onClick={runChecks}>Run checks</button></div>}
    {tab === "cartel" && r["auditor.cartel_lens"] && <CartelLens env={r["auditor.cartel_lens"].output} />}
    {tab === "question" && r["auditor.one_question"] && <OneQuestion env={r["auditor.one_question"].output} packageId={id}
      approvals={latest.approvals} messages={pkg.messages} onChange={load} />}
    {tab === "level" && r["auditor.bid_leveling"] && <Leveling env={r["auditor.bid_leveling"].output} />}
  </>);
}
