"use client";
import Tip from "./Tip";
import { useEffect, useState } from "react";
import { Check, Minus } from "lucide-react";
import { api } from "@/lib/api";
import Label from "./Label";
import { SkillTreemap } from "./Viz";

// Costs and ops: what this deployment used, which outside services are on, and how full the free database is.
export default function Ops() {
  const [u, setU] = useState<any>(null); const [h, setH] = useState<any>(null); const [v, setV] = useState<any>(null);
  const [ig, setIg] = useState<any>(null); const [map, setMap] = useState(true); const [st, setSt] = useState<any>(null);
  useEffect(() => { api("ops/integrations").then(setIg).catch(() => {}); api("ops/storage").then(setSt).catch(() => {}); api("ops/usage").then(setU); api("healthz").then(setH).catch(() => {}); api("ledger/verify").then(setV); }, []);
  if (!u) return <p className="note">Loading…</p>;
  const total = u.by_provider.reduce((a: number, r: any) => a + Number(r.tokens_in) + Number(r.tokens_out), 0);
  const calls = u.by_provider.reduce((a: number, r: any) => a + Number(r.calls), 0);
  const cached = u.by_provider.reduce((a: number, r: any) => a + Number(r.cache_hits || 0), 0);
  const errors = u.by_provider.reduce((a: number, r: any) => a + Number(r.errors || 0), 0);
  const maxRuns = Math.max(1, ...u.by_skill.map((r: any) => Number(r.runs)));
  const used = st ? Math.min(100, (st.used_mb / st.budget_mb) * 100) : 0;
  return (<>
    <div className="row between" style={{ marginBottom: 24 }}><div><h1>Costs and ops</h1><div className="sub" style={{ margin: 0 }}>Measured from this deployment.</div></div><Label kind="measured" /></div>

    <div className="grid g4 mb">
      <div className="card kpi dark"><div className="l" style={{ color: "#9ba1aa" }}>LLM calls</div><div className="n">{calls}</div><div className="d">{calls ? `${Math.round((100 * cached) / calls)}% from cache` : "none yet"}</div></div>
      <div className="card kpi"><div className="l">Tokens</div><div className="n">{total.toLocaleString()}</div><div className="d">{errors} error{errors === 1 ? "" : "s"}</div></div>
      <div className="card kpi"><div className="l">Models self-test</div><div className="n">{h?.models || "—"}</div></div>
      <div className="card kpi"><div className="l">Ledger hash chain <Tip t="Every approval and send is chained by hash; a changed row breaks the chain." /></div>
        <div className="n" style={{ color: v ? (v.ok ? "var(--good)" : "var(--bad)") : undefined }}>{v ? (v.ok ? "Intact" : "Broken") : "—"}</div><div className="d">{v?.checked ?? 0} rows checked</div></div>
    </div>

    <div className="grid g-11 mb" style={{ alignItems: "start" }}>
      <div className="card"><h2>Outside services <Tip t="Keys are read at start-up: restart the backend after editing api/.env" /></h2>
        <table><tbody>{ig && [["groq", "Groq LLM"], ["gemini", "Gemini LLM"], ["gmail", "Gmail sending and reply reading"], ["tavily", "Tavily web search"],
          ["e2b", "E2B sandbox"], ["fred", "FRED price index"]].map(([k, label]) => (<tr key={k}><td>{label}</td>
          <td style={{ textAlign: "right" }}>{ig[k] ? <span className="row" style={{ gap: 6, justifyContent: "flex-end", color: "var(--good)", fontWeight: 500 }}><Check size={15} />On</span>
            : <span className="row" style={{ gap: 6, justifyContent: "flex-end", color: "var(--faint)" }}><Minus size={15} />Off</span>}</td></tr>))}
          {ig && <tr><td>Email allow-list</td><td style={{ textAlign: "right" }}>{ig.email_allow_list} address(es){ig.gmail_sender && <div className="note">sending as {ig.gmail_sender}</div>}</td></tr>}</tbody></table>
      </div>
      <div className="card dark"><h2>Free database budget</h2>
        {st && <><div className="row" style={{ alignItems: "baseline", gap: 10 }}><span className="big">{st.used_mb} MB</span><span className="note">of {st.budget_mb} MB</span></div>
          <div className="bar" style={{ height: 10, margin: "14px 0 18px" }}><i style={{ width: `${used}%` }} /></div>
          <table><tbody>{Object.entries(st.rows).map(([k, n]) => (<tr key={k}><td className="mono" style={{ color: "#c7cad1" }}>{k}</td><td className="num">{String(n)}</td></tr>))}</tbody></table>
          <p className="note" style={{ margin: "14px 0 0" }}>Web pages are deleted after {st.ttl_hours.web_pages} h and analysis output after {st.ttl_hours.artifacts} h.</p></>}</div>
    </div>

    <div className="grid g-11">
      <div className="card"><h2>LLM usage by provider <Tip t="Groq free tier: gpt-oss-120b allows 8,000 tokens a minute and 200,000 a day. Cached answers cost nothing." /></h2><table><thead><tr><th>Provider</th><th>Model</th><th className="num">Calls</th><th className="num">Tokens</th><th className="num">Cached</th><th className="num">Errors</th></tr></thead>
        <tbody>{u.by_provider.map((r: any, i: number) => (<tr key={i}><td>{r.provider}</td><td className="mono">{r.model}</td><td className="num">{r.calls}</td>
          <td className="num">{(Number(r.tokens_in) + Number(r.tokens_out)).toLocaleString()}</td><td className="num">{r.cache_hits}</td><td className="num" style={{ color: Number(r.errors) ? "var(--bad)" : undefined }}>{r.errors}</td></tr>))}</tbody></table>
        <h2 style={{ marginTop: 26 }}>Model status</h2>
        <table><tbody>{Object.entries(h?.model_status || {}).map(([k, s]) => (<tr key={k}><td className="mono">{k}</td><td style={{ textAlign: "right" }}>{String(s)}</td></tr>))}</tbody></table>
      </div>
      <div className="card"><div className="row between" style={{ marginBottom: 12 }}><h2 style={{ margin: 0 }}>Skill runs</h2>
          <div className="row" style={{ gap: 6 }}>{["Map", "List"].map((t) => <button key={t} className={`btn small ${(t === "Map") === map ? "" : "ghost"}`} onClick={() => setMap(t === "Map")}>{t}</button>)}</div></div>
        {map ? <SkillTreemap rows={u.by_skill} /> : u.by_skill.map((r: any) => (<div key={r.skill_id} style={{ display: "grid", gridTemplateColumns: "minmax(0, 210px) 1fr 40px", gap: 12, alignItems: "center", padding: "7px 0" }}>
          <span className="mono" style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }} title={r.skill_id}>{r.skill_id}</span>
          <div className="bar" style={{ height: 8 }}><i style={{ width: `${(100 * Number(r.runs)) / maxRuns}%`, background: "var(--ink)" }} /></div>
          <span className="mono" style={{ textAlign: "right" }}>{r.runs}</span></div>))}
      </div>
    </div></>);
}
