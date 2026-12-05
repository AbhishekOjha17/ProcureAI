"use client";
import Gate from "./Gate";
import TaskTree from "./TaskTree";
import Tip from "./Tip";
import Link from "next/link";
import { useState } from "react";
import { api, runSkill } from "@/lib/api";
import Label from "./Label";

const EXAMPLES = [
  "Which line items have the biggest price spread between bidders?",
  "Total quoted value per vendor, equipment versus labour",
  "Which open orders are promised after they are needed, and by how many days?",
];

export default function Analysis() {
  const [q, setQ] = useState(EXAMPLES[0]);
  const [dataset, setDataset] = useState("bid_lines");
  const [env, setEnv] = useState<any>(null);
  const [jobId, setJobId] = useState("");
  const [chart, setChart] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [showCode, setShowCode] = useState(false);
  const [job, setJob] = useState("");

  async function run() {
    setBusy(true); setErr(""); setEnv(null); setChart(null);
    try {
      const r = await runSkill("conductor.analyze", { question: q, dataset }, setJob);
      setEnv(r.env); setJobId(r.jobId);
      for (const id of r.env.result.artifact_ids || []) {
        const a = await api(`artifacts/${id}`);
        if (a.content?.png_base64) { setChart(a.content.png_base64); break; }
      }
    } catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  }
  const r = env?.result;
  const cols = r?.table?.length ? Object.keys(r.table[0]) : [];
  return (<>
    <h1>Ask the data</h1>
    <p className="sub">Conductor writes the script, E2B runs it <Tip t="Locked-down cloud sandbox with no internet. Output is kept 24 h, then deleted to stay inside the free database." /></p>
    <div className="card">
      <div className="row"><select value={dataset} onChange={(e) => setDataset(e.target.value)}>
        <option value="bid_lines">Bid lines</option><option value="purchase_orders">Purchase orders</option><option value="vendor_messages">Vendor messages</option></select>
        <input value={q} onChange={(e) => setQ(e.target.value)} style={{ flex: 1 }} />
        <Gate skill="conductor.analyze"><button className="btn" onClick={run} disabled={busy || !q.trim()}>{busy ? "Working…" : "Ask"}</button></Gate></div>
      <div className="row" style={{ marginTop: 8, flexWrap: "wrap" }}>{EXAMPLES.map((e) => <button key={e} className="btn ghost small" onClick={() => setQ(e)}>{e}</button>)}</div>
      {busy && job && <div style={{ marginTop: 12 }}><TaskTree jobId={job} title="Conductor is writing and running the script" /></div>}
      {err && <p className="err">{err}</p>}
    </div>
    {r && (<div className="grid g-main" style={{ marginTop: 14 }}>
      <div className="card">
        <div className="row between"><h2>Answer</h2><div className="row"><Label kind="demo" />{jobId && <Link className="note" href={`/anatomy/${jobId}`}>how it was done →</Link>}</div></div>
        {r.configured === false && <p className="callout info">The sandbox is off: add <span className="mono">E2B_API_KEY</span> to <span className="mono">api/.env</span>. The script below was written but not run.</p>}
        {r.note && <p className="callout warn">{r.note}</p>}
        {r.answer && <p style={{ fontSize: 17 }}>{r.answer}</p>}
        {env.reason && !r.answer && <p className="note">{env.reason}</p>}
        {cols.length > 0 && <table><thead><tr>{cols.map((c) => <th key={c}>{c}</th>)}</tr></thead>
          <tbody>{r.table.map((row: any, i: number) => <tr key={i}>{cols.map((c) => <td key={c} className={typeof row[c] === "number" ? "num" : ""}>{typeof row[c] === "number" ? row[c].toLocaleString("en-IN") : String(row[c] ?? "")}</td>)}</tr>)}</tbody></table>}
        {chart && <img alt="chart made by the script" src={`data:image/png;base64,${chart}`} style={{ maxWidth: "100%", marginTop: 12 }} />}
      </div>
      <div className="card">
        <div className="row between"><h2>The script</h2><button className="btn ghost small" onClick={() => setShowCode(!showCode)}>{showCode ? "Hide" : "Show"}</button></div>
        {showCode && <pre className="code">{r.script}</pre>}
        {r.stdout_tail && <><h3 style={{ marginTop: 10 }}>Sandbox output</h3><pre className="code">{r.stdout_tail}</pre></>}
        {r.expires_at && <p className="note">Deleted {r.expires_at.slice(0, 16).replace("T", " ")} UTC</p>}
      </div>
    </div>)}
  </>);
}
