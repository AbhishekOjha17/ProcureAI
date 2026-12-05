"use client";
import Gate from "./Gate";
// Each agent: what it does, when it wakes, what it did last. Run it now, or switch a task off (admins).
import { useEffect, useState } from "react";
import { Play, Send } from "lucide-react";
import { api } from "@/lib/api";
import { ago, colorOf } from "@/lib/agents";
import Avatar from "./Avatar";
import Tip from "./Tip";

const STATE: Record<string, string> = { idle: "on schedule", working: "working", on_call: "on call", not_built: "round 2", off: "paused" };
const EVERY = [1, 5, 15, 30, 60, 120, 360, 1440, 10080];
const every = (m: number) => m < 60 ? `every ${m} min` : m < 1440 ? `every ${m / 60} h` : m === 1440 ? "daily" : "weekly";

export default function AgentsPage({ admin }: { admin: boolean }) {
  const [list, setList] = useState<any[]>([]);
  const [wakes, setWakes] = useState<any[]>([]);
  const [busy, setBusy] = useState("");
  const [msg, setMsg] = useState("");
  const [tg, setTg] = useState<any>(null);
  const load = () => Promise.all([api("agents").then(setList), api("agents/wakeups?limit=30").then(setWakes)]).catch((e) => setMsg(e.message));
  useEffect(() => { load(); const t = setInterval(load, 5000); return () => clearInterval(t); }, []);
  async function run(agent: string, task: string) {
    setBusy(`${agent}.${task}`); setMsg("");
    try { const r = await api(`agents/${agent}/${task}/run`, { method: "POST" }); setMsg(`${agent}: ${r.summary}`); await load(); }
    catch (e: any) { setMsg(e.message); } finally { setBusy(""); }
  }
  async function set(agent: string, task: string, body: any) {
    try { await api(`agents/${agent}/${task}`, { method: "PUT", json: body }); await load(); } catch (e: any) { setMsg(e.message); }
  }
  async function linkTelegram() {
    try { setTg(await api("telegram/link-code", { method: "POST" })); } catch (e: any) { setMsg(e.message); }
  }
  return (<>
    <div className="row between" style={{ marginBottom: 16 }}>
      <div><h1>Agents</h1><div className="sub" style={{ margin: 0 }}>Wake on their own · nothing leaves without your approval</div></div>
      <button className="btn ghost" onClick={linkTelegram}><Send size={14} />Connect Telegram</button>
    </div>
    {tg && (<div className="card" style={{ marginBottom: 14 }}>
      {tg.configured === false ? <span className="note">Add TELEGRAM_BOT_TOKEN to api/.env and restart the backend.</span> : (
        <div className="row between"><div><h2 style={{ margin: 0 }}>Send this to the bot: <span className="mono" style={{ fontSize: 16 }}>/start {tg.code}</span></h2>
          <span className="note">Valid 15 minutes · {tg.linked_chats} chat(s) already linked</span></div>
          {tg.link && <a className="btn" href={tg.link} target="_blank" rel="noreferrer"><Send size={14} />Open @{tg.bot}</a>}</div>)}
    </div>)}
    {msg && <p className="callout info" style={{ marginBottom: 14 }}>{msg}</p>}

    <div className="grid g3" style={{ marginBottom: 14 }}>
      {list.map((a) => (<div key={a.agent} id={a.agent} className="card">
        <div className="row" style={{ gap: 12, marginBottom: 10 }}><Avatar agent={a.agent} size={38} />
          <div style={{ flex: 1 }}><div className="row between"><b style={{ fontSize: 15, textTransform: "capitalize" }}>{a.agent}</b>
            <span className={`pill ${a.state === "working" ? "ok" : a.state === "idle" ? "synthetic" : "demo"}`}>{STATE[a.state] || a.state}</span></div>
            <div className="note">{a.role}</div></div></div>
        <div className="row note" style={{ gap: 14, marginBottom: 8 }}>{a.skills > 0 && <span>{a.skills_real}/{a.skills} tools built</span>}<span>{a.wakeups_24h} wake-ups today</span></div>
        {a.tasks.length === 0 && <div className="note">Works when another agent calls it.</div>}
        {a.tasks.map((t: any) => (<div key={t.task} style={{ borderTop: "1px solid var(--line)", padding: "10px 0 2px" }}>
          <div className="row between"><span style={{ fontWeight: 500 }}>{t.title}</span>
            {admin && <button className={`switch ${t.enabled ? "on" : ""}`} aria-label="On or off" onClick={() => set(a.agent, t.task, { enabled: !t.enabled })} />}</div>
          <div className="row note" style={{ gap: 8, margin: "4px 0" }}>
            {admin ? <select value={t.every_minutes} onChange={(e) => set(a.agent, t.task, { every_minutes: Number(e.target.value) })} style={{ width: "auto", padding: "2px 6px", fontSize: 12 }}>
              {EVERY.map((m) => <option key={m} value={m}>{every(m)}</option>)}</select> : <span>{every(t.every_minutes)}</span>}
            <span>· next {t.enabled ? ago(t.next_run_at) : "off"}</span></div>
          {t.last_summary && <div style={{ fontSize: 12.5, margin: "4px 0 6px" }}>{t.last_summary} <span className="note">· {ago(t.last_run_at)}</span></div>}
          <Gate skill="auditor.bid_leveling" need={3}><button className="btn ghost small" disabled={busy === `${a.agent}.${t.task}`} onClick={() => run(a.agent, t.task)}><Play size={12} />{busy === `${a.agent}.${t.task}` ? "Working…" : "Run now"}</button></Gate>
        </div>))}
      </div>))}
    </div>

    <div className="card"><div className="row between"><h2 style={{ margin: 0 }}>Wake-ups</h2>
      <Tip t="schedule = its timer fired · event = something happened (a bid, a reply) · manual = someone pressed Run now · restart = picked up unfinished work" /></div>
      <table style={{ marginTop: 8 }}><tbody>{wakes.map((w) => (<tr key={w.id}>
        <td style={{ width: 70 }} className="note">{new Date(w.at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</td>
        <td style={{ width: 120 }}><span className="row" style={{ gap: 6 }}><span style={{ width: 8, height: 8, borderRadius: 9, background: colorOf(w.agent) }} /><b style={{ fontWeight: 600, textTransform: "capitalize" }}>{w.agent}</b></span></td>
        <td style={{ width: 90 }}><span className={`pill ${w.reason === "event" ? "target" : w.reason === "manual" ? "demo" : "synthetic"}`}>{w.reason}</span></td>
        <td>{w.summary}{w.trigger && <span className="note"> · {w.trigger}</span>}</td>
        <td className="num note">{w.job_ids.length ? `${w.job_ids.length} job${w.job_ids.length > 1 ? "s" : ""}` : ""}</td></tr>))}</tbody></table>
    </div>
  </>);
}
