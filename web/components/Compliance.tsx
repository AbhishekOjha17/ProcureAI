"use client";
import Gate from "./Gate";
import TaskTree from "./TaskTree";
import Tip from "./Tip";
import { useState } from "react";
import { runSkill } from "@/lib/api";
import Label from "./Label";

const WORD: Record<string, string> = { complies: "✓ meets", does_not_comply: "✗ fails", excluded: "✗ excluded", not_stated: "? silent" };

export default function Compliance({ packageId }: { packageId: string }) {
  const [env, setEnv] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [open, setOpen] = useState<string | null>(null);
  const [job, setJob] = useState("");

  async function run() {
    setBusy(true); setErr("");
    try { setEnv((await runSkill("auditor.compliance", { package_id: packageId }, setJob)).env); }
    catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  }
  const r = env?.result;
  const vendors = r ? Object.keys(r.summary || {}) : [];
  return (<div className="card">
    <div className="row between">
      <div><h2>Spec compliance <Tip t="Every numbered spec clause checked against every bid. Numbers and line items by code, unclear clauses by the LLM with a verified quote. Click a cell for the exact words." /></h2></div>
      <div className="row"><Label kind="demo" /><Gate skill="auditor.compliance"><button className="btn" onClick={run} disabled={busy}>{busy ? "Checking…" : r ? "Check again" : "Check against spec"}</button></Gate></div>
    </div>
    {busy && job && <div style={{ margin: "10px 0" }}><TaskTree jobId={job} title="Auditor is reading the spec" /></div>}
    {err && <p className="err">{err}</p>}
    {env && !r?.clauses?.length && <p className="callout info">{env.reason}</p>}
    {r?.clauses?.length > 0 && (<>
      <table className="matrix"><thead><tr><th>Clause</th><th>What the spec asks</th>{vendors.map((v) => <th key={v} style={{ textAlign: "center" }}>Bid {v}</th>)}</tr></thead>
        <tbody>{r.clauses.map((c: any) => (<tr key={c.id}><td className="mono">{c.id}</td><td>{c.text}</td>
          {vendors.map((v) => { const cell = r.matrix[c.id][v]; const k = `${c.id}|${v}`;
            return <td key={v} className={`st ${cell.status}`} style={{ cursor: "pointer" }} onClick={() => setOpen(open === k ? null : k)}
              title={cell.evidence}>{WORD[cell.status]}</td>; })}</tr>))}</tbody></table>
      {open && (() => { const [cid, v] = open.split("|"); const cell = r.matrix[cid][v]; return (
        <div className="callout info" style={{ marginTop: 10 }}><b>Clause {cid}, bid {v}:</b> {cell.evidence}
          <br /><span className="note">Checked by: {cell.how === "llm" ? "LLM (quote verified in the bid)" : `code (${cell.how})`}</span>
          {cell.quote && <><br /><span className="mono">“{cell.quote}”</span></>}</div>); })()}
      <p className="note" style={{ marginTop: 10 }}>{env.reason || "No gaps found."} “Silent” means the bid never addresses the clause: ask the vendor, don't assume.</p>
    </>)}
  </div>);
}
