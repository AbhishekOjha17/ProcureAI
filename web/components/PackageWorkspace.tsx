"use client";
import Gate from "./Gate";
import TaskTree from "./TaskTree";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { api, inr, waitForJob } from "@/lib/api";
import CartelLens from "./CartelLens";
import OneQuestion from "./OneQuestion";
import Leveling from "./Leveling";
import Compliance from "./Compliance";
import VendorsFound from "./VendorsFound";
import UploadBid from "./UploadBid";
import AwardCard from "./AwardCard";

export default function PackageWorkspace({ id }: { id: string }) {
  const [pkg, setPkg] = useState<any>(null);
  const [latest, setLatest] = useState<any>({ results: {}, approvals: [] });
  type T = "award" | "cartel" | "question" | "level" | "spec" | "vendors";
  const [tab, setTab] = useState<T>(() => {
    const q = typeof window !== "undefined" ? new URLSearchParams(window.location.search).get("tab") : null;
    return (["award", "cartel", "question", "level", "spec", "vendors"].includes(q || "") ? q : "award") as T;
  });
  const [busy, setBusy] = useState("");
  const [jobId, setJobId] = useState<string | null>(null);
  const [err, setErr] = useState("");
  const [showUpload, setShowUpload] = useState(false);
  const [liveJob, setLiveJob] = useState("");

  const load = useCallback(async () => {
    const [p, l] = await Promise.all([api(`packages/${id}`), api(`packages/${id}/latest`)]);
    setPkg(p); setLatest(l);
    const anyJob = Object.values<any>(l.results)[0]?.job_id; if (anyJob) setJobId(anyJob);
  }, [id]);
  useEffect(() => { load().catch((e) => setErr(e.message)); }, [load]);

  async function runChecks() {
    setBusy("run"); setErr("");
    try {
      const { job_id } = await api("jobs", { json: { template: "check_bids", args: { package_id: id } } });
      setJobId(job_id); setLiveJob(job_id); await waitForJob(job_id); await load();
    } catch (e: any) { setErr(e.message); } finally { setBusy(""); }
  }

  if (!pkg) return <p className="note">{err || "Loading…"}</p>;
  const r = latest.results;
  return (<>
    <div className="row between">
      <div style={{ marginBottom: 20 }}><h1>{pkg.name}</h1><p className="sub" style={{ margin: 0 }}>{pkg.bids.length} bids, need by {pkg.need_by}, estimate {inr(pkg.estimate_inr)}</p></div>
      <div className="row">
        <Gate skill="auditor.bid_leveling"><button className="btn ghost" onClick={() => setShowUpload(!showUpload)}>Upload PDF</button></Gate>
        {jobId && <Link className="btn ghost" href={`/anatomy/${jobId}`}>How agents decided</Link>}
        <Gate skill="auditor.bid_leveling"><button className="btn" onClick={runChecks} disabled={!!busy}>{busy ? "Running…" : "Run checks"}</button></Gate>
      </div>
    </div>
    {showUpload && <UploadBid packageId={id} projectId={pkg.project_id} onDone={load} onClose={() => setShowUpload(false)} />}
    {liveJob && <div className="mb"><TaskTree jobId={liveJob} title="Auditor is checking the bids" onDone={() => setTimeout(() => setLiveJob(""), 4000)} /></div>}
    {err && <p className="err">{err}</p>}
    <div className="grid g4" style={{ marginBottom: 8, gridTemplateColumns: `repeat(${Math.min(Math.max(pkg.bids.length, 4), 6)}, 1fr)` }}>
      {pkg.bids.map((b: any) => (<div key={b.id} className="card"><div className="row between"><b>Bid {b.short}</b>
        <a className="note" href={`/api/proxy/documents/${b.document_id}/pdf`} target="_blank">PDF</a></div>
        <div className="note">{b.vendor}{b.pdf_meta?.read_by && <>, uploaded</>}</div><div style={{ fontSize: 22, fontWeight: 600, letterSpacing: "-0.02em", marginTop: 8 }}>{b.total == null ? <span className="note">{b.hidden_reason}</span> : inr(b.total)}</div></div>))}
    </div>
    <div className="tabs">
      <button className={tab === "award" ? "on" : ""} onClick={() => setTab("award")}>Award</button>
      <button className={tab === "cartel" ? "on" : ""} onClick={() => setTab("cartel")}>Cartel Lens</button>
      <button className={tab === "question" ? "on" : ""} onClick={() => setTab("question")}>One Question</button>
      <button className={tab === "level" ? "on" : ""} onClick={() => setTab("level")}>Leveling</button>
      <button className={tab === "spec" ? "on" : ""} onClick={() => setTab("spec")}>Spec compliance</button>
      <button className={tab === "vendors" ? "on" : ""} onClick={() => setTab("vendors")}>Vendors & track record</button>
    </div>
    {!Object.keys(r).length && !busy && ["award", "cartel", "question", "level"].includes(tab) && <div className="card"><p>No checks have run on this package yet.</p><button className="btn" onClick={runChecks}>Run checks</button></div>}
    {tab === "award" && Object.keys(r).length > 0 && <AwardCard packageId={id} env={r["auditor.award"]?.output} approvals={latest.approvals || []}
      go={(t) => { setTab(t); window.scrollTo({ top: 0, behavior: "smooth" }); }} onChange={() => load()} />}
    {tab === "cartel" && r["auditor.cartel_lens"] && <CartelLens env={r["auditor.cartel_lens"].output} />}
    {tab === "question" && r["auditor.one_question"] && <OneQuestion env={r["auditor.one_question"].output} packageId={id}
      approvals={latest.approvals} messages={pkg.messages} onChange={load} />}
    {tab === "level" && r["auditor.bid_leveling"] && <Leveling env={r["auditor.bid_leveling"].output} />}
    {tab === "spec" && <Compliance packageId={id} />}
    {tab === "vendors" && <VendorsFound packageId={id} />}
  </>);
}
