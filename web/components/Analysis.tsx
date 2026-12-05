"use client";
import Gate from "./Gate";
import TaskTree from "./TaskTree";
import Tip from "./Tip";
import Link from "next/link";
import { useState } from "react";
import { ArrowUp, Code2, Database } from "lucide-react";
import { api, runSkill } from "@/lib/api";
import Label from "./Label";

// Ask a question about one table. Conductor writes a Python script, E2B runs it, and the answer, table and chart come back.
const DATASETS = {
  bid_lines: { name: "Bid lines", about: "Every priced line of every bid", examples: [
    "Which line items have the biggest price spread between bidders?",
    "Total quoted value per vendor, equipment versus labour",
    "Which vendor is cheapest on labour lines?"] },
  purchase_orders: { name: "Purchase orders", about: "Open orders after award", examples: [
    "Which open orders are promised after they are needed, and by how many days?",
    "Total order value per vendor",
    "Which orders have the highest chance of being late?"] },
  vendor_messages: { name: "Vendor messages", about: "Emails we sent and replies", examples: [
    "How many messages did we send and receive per vendor?",
    "Which vendors have not replied yet?",
    "Average reply time per vendor in hours"] },
} as const;
type Dataset = keyof typeof DATASETS;

export default function Analysis() {
  const [dataset, setDataset] = useState<Dataset>("bid_lines");
  const [q, setQ] = useState<string>(DATASETS.bid_lines.examples[0]);
  const [env, setEnv] = useState<any>(null);
  const [jobId, setJobId] = useState("");
  const [chart, setChart] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [showCode, setShowCode] = useState(false);
  const [job, setJob] = useState("");
  const [asked, setAsked] = useState<{ q: string; d: Dataset }[]>([]);

  async function run(question = q, ds = dataset) {
    if (!question.trim() || busy) return;
    setBusy(true); setErr(""); setEnv(null); setChart(null); setShowCode(false);
    setAsked((a) => [{ q: question, d: ds }, ...a.filter((x) => x.q !== question)].slice(0, 6));
    try {
      const r = await runSkill("conductor.analyze", { question, dataset: ds }, setJob);
      setEnv(r.env); setJobId(r.jobId);
      for (const id of r.env.result.artifact_ids || []) {
        const a = await api(`artifacts/${id}`);
        if (a.content?.png_base64) { setChart(a.content.png_base64); break; }
      }
    } catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  }
  const pickDataset = (d: Dataset) => { setDataset(d); setQ(DATASETS[d].examples[0]); };
  const r = env?.result;
  const cols = r?.table?.length ? Object.keys(r.table[0]) : [];
  const usedName = r?.dataset ? DATASETS[r.dataset as Dataset]?.name || r.dataset : null;

  return (<>
    <div style={{ marginBottom: 24 }}><h1>Ask the data</h1>
      <div className="sub" style={{ margin: 0 }}>Conductor writes a Python script and runs it in a locked sandbox <Tip t="E2B cloud sandbox with no internet. Output is kept 24 hours, then deleted to stay inside the free database." /></div></div>

    <div className="card mb" style={{ padding: 0, overflow: "hidden" }}>
      <div className="row" style={{ gap: 0, borderBottom: "1px solid var(--line)", flexWrap: "nowrap", overflowX: "auto" }}>
        {(Object.keys(DATASETS) as Dataset[]).map((k) => (<button key={k} type="button" onClick={() => pickDataset(k)}
          style={{ border: 0, background: dataset === k ? "#fff" : "#f7f8fa", padding: "14px 22px", font: "inherit", cursor: "pointer", textAlign: "left", flex: 1, minWidth: 180,
            borderRight: "1px solid var(--line)", boxShadow: dataset === k ? "inset 0 -2px 0 var(--ink)" : "none" }}>
          <span className="row" style={{ gap: 8, fontWeight: 600, color: dataset === k ? "var(--ink)" : "var(--muted)" }}><Database size={14} />{DATASETS[k].name}</span>
          <span className="note" style={{ fontSize: 12.5 }}>{DATASETS[k].about}</span></button>))}
      </div>
      <form onSubmit={(e) => { e.preventDefault(); run(); }} style={{ padding: 22 }}>
        <div className="row" style={{ flexWrap: "nowrap", gap: 12 }}>
          <input value={q} onChange={(e) => setQ(e.target.value)} aria-label="Your question" placeholder="Ask anything about this table"
            style={{ fontSize: 16, padding: "13px 16px", borderRadius: 12 }} />
          <Gate skill="conductor.analyze"><button className="btn" type="submit" disabled={busy || !q.trim()} style={{ padding: "12px 18px" }}><ArrowUp size={15} />{busy ? "Working…" : "Ask"}</button></Gate>
        </div>
        <div className="row" style={{ marginTop: 14, gap: 8 }}>
          {DATASETS[dataset].examples.map((e) => <button key={e} type="button" className="chip" style={{ fontWeight: 500, fontSize: 13 }} onClick={() => { setQ(e); run(e); }}>{e}</button>)}
        </div>
        {busy && job && <div style={{ marginTop: 18 }}><TaskTree jobId={job} title="Conductor is writing and running the script" /></div>}
        {err && <p className="err" style={{ marginBottom: 0 }}>{err}</p>}
      </form>
    </div>

    {!r && !busy && asked.length === 0 && (<div className="grid g3">
      {[["1", "Pick a table", "Bid lines, orders or vendor messages."], ["2", "Ask in plain words", "Conductor turns it into a Python script."], ["3", "Get the answer", "A sentence, a table and a chart, with the script shown."]].map(([n, t, d]) => (
        <div key={n} className="card" style={{ display: "grid", gap: 6 }}><span className="fig" style={{ fontSize: 22, color: "var(--accent)" }}>{n}</span><b style={{ fontWeight: 600 }}>{t}</b><span className="note">{d}</span></div>))}
    </div>)}

    {r && (<>
      <div className="card dark mb" style={{ padding: "26px 28px" }}>
        <div className="row between" style={{ marginBottom: 10 }}><span className="note">Answer{usedName ? `, from ${usedName.toLowerCase()}` : ""}</span>
          <div className="row" style={{ gap: 14 }}><Label kind="demo" />{jobId && <Link href={`/anatomy/${jobId}`} style={{ color: "#fff", fontSize: 13, fontWeight: 500 }}>How it was done</Link>}</div></div>
        {r.configured === false && <p style={{ margin: 0, fontSize: 16 }}>The sandbox is off. Add <span className="mono">E2B_API_KEY</span> to <span className="mono">api/.env</span>; the script below was written but not run.</p>}
        {r.answer && <p style={{ margin: 0, fontSize: 21, fontWeight: 500, lineHeight: 1.4, letterSpacing: "-0.01em", maxWidth: 900 }}>{r.answer}</p>}
        {env.reason && !r.answer && r.configured !== false && <p style={{ margin: 0 }}>{env.reason}</p>}
        {r.note && <p className="note" style={{ margin: "12px 0 0" }}>{r.note}</p>}
      </div>

      {(chart || cols.length > 0) && (<div className={`grid ${chart && cols.length ? "g2" : ""} mb`} style={{ alignItems: "start" }}>
        {chart && <div className="card"><h2>Chart</h2><img alt="Chart made by the script" src={`data:image/png;base64,${chart}`} style={{ width: "100%", borderRadius: 8 }} /></div>}
        {cols.length > 0 && <div className="card" style={{ overflowX: "auto" }}><div className="row between"><h2>Table</h2><span className="note mono">{r.table.length} rows</span></div>
          <table><thead><tr>{cols.map((c) => <th key={c} className={typeof r.table[0][c] === "number" ? "num" : ""}>{c.replace(/_/g, " ")}</th>)}</tr></thead>
            <tbody>{r.table.map((row: any, i: number) => <tr key={i}>{cols.map((c) => <td key={c} className={typeof row[c] === "number" ? "num" : ""}>{typeof row[c] === "number" ? row[c].toLocaleString("en-IN") : String(row[c] ?? "")}</td>)}</tr>)}</tbody></table></div>}
      </div>)}

      <div className="card mb">
        <div className="row between"><h2 style={{ margin: 0 }}><span className="row" style={{ gap: 8 }}><Code2 size={16} />The script</span></h2>
          <div className="row" style={{ gap: 14 }}>{r.expires_at && <span className="note">Deleted {r.expires_at.slice(0, 16).replace("T", " ")} UTC</span>}
            <button className="btn ghost small" onClick={() => setShowCode(!showCode)}>{showCode ? "Hide" : "Show"}</button></div></div>
        {showCode && <pre className="code" style={{ marginTop: 14 }}>{r.script}</pre>}
        {showCode && r.stdout_tail && <><h3 style={{ marginTop: 16 }}>Sandbox output</h3><pre className="code">{r.stdout_tail}</pre></>}
      </div>
    </>)}

    {asked.length > 1 && (<div className="card"><h2>Asked this session</h2>
      <div className="row" style={{ gap: 8 }}>{asked.slice(1).map((a) => <button key={a.q} type="button" className="chip" style={{ fontWeight: 500, fontSize: 13 }}
        onClick={() => { setDataset(a.d); setQ(a.q); run(a.q, a.d); }}>{a.q}</button>)}</div></div>)}
  </>);
}
