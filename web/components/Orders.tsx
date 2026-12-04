"use client";
import { useEffect, useState } from "react";
import { api, inr, waitForJob } from "@/lib/api";
import Label from "./Label";
import { act } from "@/lib/actions";

export default function Orders() {
  const [pos, setPos] = useState<any[]>([]);
  const [job, setJob] = useState<any>(null);
  const [card, setCard] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  useEffect(() => { api("purchase-orders").then(setPos).catch((e) => setErr(e.message)); api("models/cards").then(setCard).catch(() => {}); }, []);
  async function run() {
    setBusy(true); setErr("");
    try { const { job_id } = await api("jobs", { json: { template: "watch_orders" } }); setJob(await waitForJob(job_id)); }
    catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  }
  const rows = Object.fromEntries((job?.steps || []).filter((s: any) => s.output).map((s: any) => [s.output.result.po.id, s.output.result]));
  const t = Object.fromEntries((card?.next_action?.table || []).map((r: any) => [r.policy, r]));
  return (<>
    <div className="row between"><div><h1>Open orders</h1><p className="sub">Tracker picks today's move for each order. PPO policy next to the rule-based baseline.</p></div>
      <button className="btn" onClick={run} disabled={busy}>{busy ? "Thinking…" : "Pick today's moves"}</button></div>
    {err && <p className="err">{err}</p>}
    <div className="grid g-main">
      <div className="card"><table><thead><tr><th>Order</th><th>Vendor</th><th className="num">Value</th><th>Need by</th><th>Promised</th><th>PPO picks</th><th>Rules pick</th></tr></thead>
        <tbody>{pos.map((p) => { const r = rows[p.id]; return (<tr key={p.id}><td><b>{p.item}</b></td><td>{p.short}</td><td className="num">{inr(p.amount_inr)}</td><td style={{ whiteSpace: "nowrap" }}>{p.need_by}</td><td style={{ whiteSpace: "nowrap" }}>{p.promised_date}</td>
          <td>{r ? <><b>{act(r.chosen)}</b>{r.ppo[0].needs_human && <span className="pill human" style={{ marginLeft: 6 }}>person</span>}<br /><span className="note">{Math.round(r.ppo[0].probability * 100)}% · then {act(r.ppo[1].action).toLowerCase()}</span></> : "—"}</td>
          <td>{r ? <span className={r.agree ? "" : "pill target"}>{act(r.rule_based)}</span> : "—"}</td></tr>); })}</tbody></table>
        {!job && <p className="note">Click "Pick today's moves".</p>}</div>
      <div className="card">
        <div className="row between"><h2>How the policy was tested</h2><Label kind="simulated" /></div>
        <p className="note">3,000 simulated orders the policy never trained on.</p>
        <table><thead><tr><th>Policy</th><th className="num">On time</th><th className="num">Days late</th><th className="num">Human touches</th></tr></thead>
          <tbody>{["ppo", "rule_based", "always_wait", "a2c"].filter((k) => t[k]).map((k) => (<tr key={k}><td>{k}</td><td className="num">{Math.round(t[k].on_time_rate * 1000) / 10}%</td>
            <td className="num">{t[k].mean_days_late}</td><td className="num">{t[k].human_touches_per_po}</td></tr>))}</tbody></table>
        <p className="note">Simulator results, not field results. Moves that cost money or need a person always wait for approval.</p>
      </div>
    </div></>);
}
