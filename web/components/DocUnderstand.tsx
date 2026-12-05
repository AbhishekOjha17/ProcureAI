"use client";
// Upload any project document and see what the agent understood: diagram structure, facts, checks, and warnings.
import { useState } from "react";
import { upload, api } from "@/lib/api";
import Gate from "./Gate";
import Tip from "./Tip";
import PageReader from "./PageReader";

export default function DocUnderstand({ projectId, onDone }: { projectId: string; onDone?: () => void }) {
  const [r, setR] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [msg, setMsg] = useState("");
  const [fname, setFname] = useState("");
  async function send(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault(); setBusy(true); setErr(""); setMsg("");
    const form = new FormData(e.currentTarget); form.append("project_id", projectId);
    setFname((form.get("file") as File | null)?.name || "");
    try { setR(await upload("documents/understand", form)); } catch (x: any) { setErr(x.message); } finally { setBusy(false); }
  }
  async function useSchedule() {
    try { const x = await api(`projects/${projectId}/schedule/import/${r.document_id}`, { method: "POST" }); setMsg(`Schedule replaced: ${x.activities} activities, ${x.project_days} days. Tracker uses it on its next wake-up.`); onDone?.(); }
    catch (x: any) { setErr(x.message); }
  }
  const g = r?.structure?.graph;
  return (<form onSubmit={send}>
    <h3>Any document <Tip t="Mermaid diagrams, JSON, data sheets, drawings (title block + tags), schedules (Mermaid gantt, CSV, Excel), diagram images (vision). Big tables are profiled in the E2B sandbox." /></h3>
    <input name="file" type="file" accept=".mmd,.mermaid,.json,.pdf,.png,.jpg,.jpeg,.csv,.xlsx" required />
    <div style={{ marginTop: 8 }}><Gate skill="docs.understand"><button className="btn small" disabled={busy}>{busy ? "Reading…" : "Understand it"}</button></Gate></div>
    {err && <p className="err">{err}</p>}
    {r && (<div className="callout info" style={{ marginTop: 10 }}>
      <div className="row between"><b>{r.summary}</b><span className="pill synthetic">{r.kind}</span></div>
      {Object.keys(r.facts || {}).length > 0 && <table style={{ marginTop: 6 }}><tbody>{Object.entries(r.facts).slice(0, 10).map(([k, v]) => (
        <tr key={k}><td className="note">{k.replaceAll("_", " ")}</td><td className="mono">{Array.isArray(v) ? v.join(" → ") : String(v)}</td></tr>))}</tbody></table>}
      {r.structure?.diagram === "flowchart" && g?.edges?.length > 0 && <div className="mono" style={{ marginTop: 6, fontSize: 11.5 }}>{g.edges.slice(0, 8).map((e: any, i: number) => <div key={i}>{e.src ?? e.from ?? e[0]} → {e.dst ?? e.to ?? e[1]}{e.label ? ` (${e.label})` : ""}</div>)}</div>}
      {(r.checks || []).map((c: any, i: number) => <div key={i} className="note">{c.ok ? "✓" : "✗"} {c.name.replaceAll("_", " ")}: {typeof c.detail === "string" ? c.detail : JSON.stringify(c.detail)}</div>)}
      {(r.warnings || []).map((w: string, i: number) => <div key={i} className="err">{w}</div>)}
      {r.how && <div className="note" style={{ marginTop: 4 }}>How: {typeof r.how === "string" ? r.how : JSON.stringify(r.how)}</div>}
      {r.structure?.schedule_rows?.length > 0 && <div style={{ marginTop: 8 }}><Gate skill="docs.understand" need={3}><button type="button" className="btn small" onClick={useSchedule}>Use as project schedule</button></Gate></div>}
      {msg && <p className="note">{msg}</p>}
    </div>)}
    {r?.document_id && fname.toLowerCase().endsWith(".pdf") && <PageReader key={r.document_id} documentId={r.document_id} filename={fname} />}
  </form>);
}
