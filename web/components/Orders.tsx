"use client";
import { useEffect, useRef, useState } from "react";
import { api, inr, waitForJob } from "@/lib/api";
import Label from "./Label";
import { act } from "@/lib/actions";
import { CriticalPath, LeadTimes, OrderPanel } from "./OrderTools";
import FollowupPriority from "./FollowupPriority";
import { DateDumbbell } from "./Viz";

const POLICY: Record<string, string> = { ppo: "PPO (ours)", rule_based: "Rules", always_wait: "Always wait", a2c: "A2C" };

export default function Orders() {
  const [pos, setPos] = useState<any[]>([]);
  const [job, setJob] = useState<any>(null);
  const [card, setCard] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [sel, setSel] = useState<any>(null);
  const panel = useRef<HTMLDivElement>(null);
  useEffect(() => {
    api("purchase-orders").then(setPos).catch((e) => setErr(e.message)); api("models/cards").then(setCard).catch(() => {});
    // Tracker runs this on its own every morning: show its latest picks without a click
    api("jobs?limit=40").then(async (js: any[]) => {
      const last = js.find((j) => ["tracker_watch", "watch_orders"].includes(j.template) && j.status !== "failed");
      if (last) setJob(await api(`jobs/${last.id}`));
    }).catch(() => {});
  }, []);
  useEffect(() => { if (sel) panel.current?.scrollIntoView({ behavior: "smooth", block: "start" }); }, [sel]);
  async function run() {
    setBusy(true); setErr("");
    try { const { job_id } = await api("jobs", { json: { template: "watch_orders" } }); setJob(await waitForJob(job_id)); }
    catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  }
  const rows = Object.fromEntries((job?.steps || []).filter((s: any) => s.skill_id === "tracker.next_action" && s.output).map((s: any) => [s.output.result.po.id, s.output.result]));
  const t = Object.fromEntries((card?.next_action?.table || []).map((r: any) => [r.policy, r]));
  return (<>
    <div className="row between" style={{ marginBottom: 24 }}><div><h1>Open orders</h1>
      <div className="sub" style={{ margin: 0 }}>Tracker's pick for each order, next to the rule-based pick{job?.updated_at ? `. Updated ${new Date(job.updated_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}` : ""}.</div></div>
      <button className="btn" onClick={run} disabled={busy}>{busy ? "Thinking…" : "Pick again"}</button></div>
    {err && <p className="err">{err}</p>}

    <FollowupPriority />

    <div className="card mb">
      <table>
        <thead><tr><th style={{ width: "26%" }}>Order</th><th className="num">Value</th><th>Need by</th><th>Promised</th><th style={{ width: "24%" }}>Tracker picks</th><th>Rules pick</th><th /></tr></thead>
        <tbody>{pos.map((p) => { const r = rows[p.id]; const late = p.promised_date && p.need_by && p.promised_date > p.need_by;
          return (<tr key={p.id} style={sel?.id === p.id ? { background: "#f7f8fa" } : undefined}>
            <td><b style={{ fontWeight: 600 }}>{p.item}</b><div className="note" style={{ marginTop: 2 }}>Bid {p.short}{p.vendor ? `, ${p.vendor}` : ""}</div></td>
            <td className="num">{inr(p.amount_inr)}</td>
            <td className="mono" style={{ whiteSpace: "nowrap" }}>{p.need_by}</td>
            <td className="mono" style={{ whiteSpace: "nowrap", color: late ? "var(--bad)" : undefined }}>{p.promised_date}{late && <div style={{ fontFamily: "var(--font)", fontSize: 12 }}>after need-by</div>}</td>
            <td>{r ? <><b style={{ fontWeight: 600 }}>{act(r.chosen)}</b>
              <div className="note" style={{ marginTop: 2 }}><span className="mono">{Math.round(r.ppo[0].probability * 100)}%</span>, then {act(r.ppo[1].action).toLowerCase()}</div>
              {r.ppo[0].needs_human && <div style={{ color: "var(--warn)", fontSize: 12.5, fontWeight: 500, marginTop: 2 }}>Needs a person</div>}</> : <span className="note">Not picked yet</span>}</td>
            <td>{r ? <>{act(r.rule_based)}{!r.agree && <div style={{ color: "var(--warn)", fontSize: 12.5, marginTop: 2 }}>Differs from Tracker</div>}</> : "—"}</td>
            <td style={{ textAlign: "right" }}><button className={`btn small ${sel?.id === p.id ? "" : "ghost"}`} onClick={() => setSel(sel?.id === p.id ? null : p)}>{sel?.id === p.id ? "Close" : "Act"}</button></td>
          </tr>); })}</tbody></table>
      {pos.length === 0 && !err && <p className="note">Loading orders…</p>}
    </div>
    {pos.length > 0 && <div className="card mb"><h2>Promised vs needed</h2>
      <p className="note" style={{ margin: "-6px 0 12px" }}>Ring = the day we need it. Dot = the day the vendor promised.</p>
      <DateDumbbell pos={pos} /></div>}
    <div ref={panel}>{sel && <OrderPanel key={sel.id} po={sel} onClose={() => setSel(null)} />}</div>

    <LeadTimes />
    <CriticalPath />

    <div className="card dark">
      <div className="row between"><h2>How Tracker's policy was tested</h2><Label kind="simulated" /></div>
      <p className="note" style={{ margin: "-6px 0 18px" }}>3,000 held-out simulated orders. On time, average days late, and how often a person had to step in.</p>
      <div className="stats">{["ppo", "rule_based", "always_wait", "a2c"].filter((k) => t[k]).map((k) => (<div key={k}>
        <span className="l">{POLICY[k] || k}</span>
        <span className="n fig" style={k === "ppo" ? { color: "#7ee2a8" } : undefined}>{Math.round(t[k].on_time_rate * 1000) / 10}%</span>
        <span className="d">{t[k].mean_days_late} days late, {t[k].human_touches_per_po} touches</span></div>))}</div>
    </div>
  </>);
}
