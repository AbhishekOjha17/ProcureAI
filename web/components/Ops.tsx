"use client";
import Tip from "./Tip";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";

export default function Ops() {
  const [u, setU] = useState<any>(null); const [h, setH] = useState<any>(null); const [v, setV] = useState<any>(null);
  const [ig, setIg] = useState<any>(null); const [st, setSt] = useState<any>(null);
  useEffect(() => { api("ops/integrations").then(setIg).catch(() => {}); api("ops/storage").then(setSt).catch(() => {}); api("ops/usage").then(setU); api("healthz").then(setH).catch(() => {}); api("ledger/verify").then(setV); }, []);
  if (!u) return <p className="note">Loading…</p>;
  const total = u.by_provider.reduce((a: number, r: any) => a + Number(r.tokens_in) + Number(r.tokens_out), 0);
  return (<>
    <h1>Costs and ops</h1><p className="sub">Measured from this deployment</p>
    <div className="grid g4" style={{ marginBottom: 14 }}>
      <div className="card kpi"><div className="n">{u.by_provider.reduce((a: number, r: any) => a + Number(r.calls), 0)}</div><div className="l">LLM calls</div></div>
      <div className="card kpi"><div className="n">{total.toLocaleString()}</div><div className="l">tokens</div></div>
      <div className="card kpi"><div className="n">{h?.models || "—"}</div><div className="l">models self-test</div></div>
      <div className="card kpi"><div className="n">{v?.ok ? "intact" : "broken"}</div><div className="l">ledger hash chain ({v?.checked} rows)</div></div>
    </div>
    <div className="grid g2" style={{ marginBottom: 14 }}>
      <div className="card"><h2>Outside services <Tip t="Keys are read at start-up: restart the backend after editing api/.env" /></h2>
        <table><tbody>{ig && [["groq", "Groq LLM"], ["gemini", "Gemini LLM"], ["gmail", "Gmail sending + reply reading"], ["tavily", "Tavily web search"],
          ["e2b", "E2B sandbox"], ["fred", "FRED price index"]].map(([k, label]) => (<tr key={k}><td>{label}</td>
          <td>{ig[k] ? <span className="pill ok">on</span> : <span className="pill demo">off</span>}</td></tr>))}
          {ig && <tr><td>Email allow-list</td><td>{ig.email_allow_list} address(es){ig.gmail_sender && <span className="note"> · sending as {ig.gmail_sender}</span>}</td></tr>}</tbody></table>
</div>
      <div className="card"><h2>Free database budget</h2>
        {st && <><div className="row between"><b>{st.used_mb} MB used</b><span className="note">limit {st.budget_mb} MB</span></div>
          <div style={{ background: "var(--line)", borderRadius: 6, height: 10, margin: "8px 0" }}><div style={{ width: `${Math.min(100, (st.used_mb / st.budget_mb) * 100)}%`, background: "var(--ink)", height: 10, borderRadius: 6 }} /></div>
          <table><tbody>{Object.entries(st.rows).map(([k, n]) => (<tr key={k}><td className="mono">{k}</td><td className="num">{String(n)} rows</td></tr>))}</tbody></table>
          <p className="note">Web pages are deleted after {st.ttl_hours.web_pages} h and analysis output after {st.ttl_hours.artifacts} h, automatically.</p></>}</div>
    </div>
    <div className="grid g2">
      <div className="card"><h2>LLM usage by provider <Tip t="Groq free tier: gpt-oss-120b allows 8,000 tokens a minute and 200,000 a day. Cached answers cost nothing." /></h2><table><thead><tr><th>Provider</th><th>Model</th><th className="num">Calls</th><th className="num">Tokens</th><th className="num">Cache hits</th><th className="num">Errors</th></tr></thead>
        <tbody>{u.by_provider.map((r: any, i: number) => (<tr key={i}><td>{r.provider}</td><td className="mono">{r.model}</td><td className="num">{r.calls}</td>
          <td className="num">{(Number(r.tokens_in) + Number(r.tokens_out)).toLocaleString()}</td><td className="num">{r.cache_hits}</td><td className="num">{r.errors}</td></tr>))}</tbody></table>
</div>
      <div className="card"><h2>Skill runs</h2><table><tbody>{u.by_skill.map((r: any) => (<tr key={r.skill_id}><td className="mono">{r.skill_id}</td><td className="num">{r.runs}</td></tr>))}</tbody></table>
        <h2 style={{ marginTop: 18 }}>Model status</h2>
        <table><tbody>{Object.entries(h?.model_status || {}).map(([k, s]) => (<tr key={k}><td className="mono">{k}</td><td>{String(s)}</td></tr>))}</tbody></table></div>
    </div></>);
}
