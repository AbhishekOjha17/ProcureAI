"use client";
import Tip from "./Tip";
import { useState } from "react";
import { runSkill } from "@/lib/api";
import Label from "./Label";

function NotConfigured({ what }: { what: string }) {
  return <p className="callout info">Web search is off: {what} needs a <span className="mono">TAVILY_API_KEY</span> in <span className="mono">api/.env</span>.</p>;
}
const host = (u: string) => { try { return new URL(u).hostname.replace(/^www\./, ""); } catch { return u; } };

export default function VendorsFound({ packageId }: { packageId: string }) {
  const [found, setFound] = useState<any>(null);
  const [record, setRecord] = useState<any>(null);
  const [busy, setBusy] = useState("");
  const [err, setErr] = useState("");
  async function go(kind: "found" | "record") {
    setBusy(kind); setErr("");
    try {
      const { env } = await runSkill(kind === "found" ? "scout.vendor_discovery" : "auditor.track_record", { package_id: packageId });
      (kind === "found" ? setFound : setRecord)(env);
    } catch (e: any) { setErr(e.message); } finally { setBusy(""); }
  }
  return (<div className="grid g2">
    <div className="card">
      <div className="row between"><h2>New vendors to invite <Tip t="Scout searches for other makers and suppliers. Leads only: check each before inviting." /></h2>
        <div className="row"><Label kind="sourced" /><button className="btn small" onClick={() => go("found")} disabled={!!busy}>{busy === "found" ? "Searching…" : "Search the web"}</button></div></div>
      {err && <p className="err">{err}</p>}
      {found?.result?.configured === false && <NotConfigured what="vendor search" />}
      {found?.result?.candidates?.length === 0 && found.result.configured && <p className="note">{found.reason || "Nothing found."}</p>}
      {found?.result?.candidates?.length > 0 && <table><thead><tr><th>Company</th><th>Why it fits</th><th>Source</th></tr></thead><tbody>
        {found.result.candidates.map((c: any, i: number) => (<tr key={i}><td><b>{c.name}</b>{c.city && <div className="note">{c.city}</div>}</td><td>{c.why}</td>
          <td>{(c.sources || []).slice(0, 1).map((s: any) => { const u = typeof s === "string" ? s : s.url || s.ref; return <a key={u} href={u} target="_blank" rel="noreferrer">{host(u)}</a>; })}</td></tr>))}</tbody></table>}
      {found?.result?.pages_stored > 0 && <p className="note">{found.result.pages_stored} pages kept for 72 hours, then deleted automatically.</p>}
    </div>
    <div className="card">
      <div className="row between"><h2>Public track record <Tip t="Public web search for blacklisting, debarment, fraud or penalty news about each bidder. No result is never called clean." /></h2>
        <div className="row"><Label kind="sourced" /><button className="btn small" onClick={() => go("record")} disabled={!!busy}>{busy === "record" ? "Checking…" : "Check bidders"}</button></div></div>
      {record?.result?.configured === false && <NotConfigured what="the track-record check" />}
      {record?.result?.vendors?.length > 0 && <table><thead><tr><th>Bidder</th><th>Result</th><th>Sources</th></tr></thead><tbody>
        {record.result.vendors.map((v: any) => (<tr key={v.short}><td><b>{v.short} · {v.vendor}</b></td>
          <td>{v.red_flag ? <span className="pill flag">red flag</span> : <span className="pill ok">{v.public_search}</span>}
            {v.red_flag && <div className="note">{v.public_search}</div>}
            {(v.findings || []).filter((f: any) => f.red_flag).map((f: any, i: number) => <div key={i} className="note">• {f.summary}</div>)}</td>
          <td>{(v.findings || []).slice(0, 3).map((f: any, i: number) => <div key={i}><a href={f.source_url} target="_blank" rel="noreferrer">{host(f.source_url)}</a></div>)}
            {!v.findings?.length && <span className="note">—</span>}</td></tr>))}</tbody></table>}
      {record?.result?.note && <p className="note">{record.result.note}</p>}
    </div>
  </div>);
}
