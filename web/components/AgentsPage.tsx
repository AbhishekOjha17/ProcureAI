"use client";
import Gate from "./Gate";
// Each agent: what it does, when it wakes, what it did last. Run it now, or switch a task off (admins).
// Below: every wake-up today on a timeline, grouped by hour.
import { Fragment, useEffect, useState } from "react";
import { Play, Send } from "lucide-react";
import { api } from "@/lib/api";
import { ago } from "@/lib/agents";
import Avatar from "./Avatar";

const STATE: Record<string, string> = { idle: "on schedule", working: "working now", on_call: "on call", not_built: "round 2", off: "paused" };
const EVERY = [1, 5, 15, 30, 60, 120, 360, 1440, 10080];
const every = (m: number) => m < 60 ? `every ${m} min` : m < 1440 ? `every ${m / 60} h` : m === 1440 ? "daily" : "weekly";
const hhmm = (d: string) => new Date(d).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
const WHY: Record<string, string> = { schedule: "Schedule", event: "Event", manual: "Run by a person", restart: "Picked up after a restart" };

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

  let lastHour = "";
  return (<>
    <div className="row between" style={{ marginBottom: 24 }}>
      <div><h1>Agents</h1><div className="sub" style={{ margin: 0 }}>They wake on their own. Nothing leaves without your approval.</div></div>
      <button className="btn ghost" onClick={linkTelegram}><Send size={14} />Connect Telegram</button>
    </div>
    {tg && (<div className="card mb">
      {tg.configured === false ? <span className="note">Add TELEGRAM_BOT_TOKEN to api/.env and restart the backend.</span> : (
        <div className="row between"><div><h2 style={{ margin: 0 }}>Send this to the bot: <span className="mono" style={{ fontSize: 16 }}>/start {tg.code}</span></h2>
          <span className="note">Valid 15 minutes. {tg.linked_chats} chat(s) already linked.</span></div>
          {tg.link && <a className="btn" href={tg.link} target="_blank" rel="noreferrer"><Send size={14} />Open @{tg.bot}</a>}</div>)}
    </div>)}
    {msg && <p className="callout info mb">{msg}</p>}

    <div className="card mb">
      <table className="roster">
        <thead><tr><th>Agent</th><th>Job</th><th>Runs</th><th>Last result</th><th /></tr></thead>
        <tbody>{list.map((a) => {
          const tasks = a.tasks.length ? a.tasks : [null];
          return (<Fragment key={a.agent}>{tasks.map((t: any, i: number) => (
            <tr key={t?.task || "none"} id={i === 0 ? a.agent : undefined} className={i > 0 ? "cont" : undefined}>
              {i === 0 && <td rowSpan={tasks.length}><div className="agent-cell"><Avatar agent={a.agent} size={38} />
                <div><b>{a.agent}</b><span className="note">{a.role}</span>
                  <div className="note" style={{ marginTop: 6, fontSize: 12.5 }}>{a.skills > 0 ? `${a.skills_real} of ${a.skills} tools, ` : ""}{a.wakeups_24h} wake-ups today</div></div></div></td>}
              {!t ? (<><td className="note">Works when another agent calls it</td><td className="when" style={{ color: "var(--muted)" }}>{STATE[a.state] || a.state}</td><td /><td /></>) : (<>
                <td><div className="row" style={{ gap: 10, flexWrap: "nowrap", alignItems: "flex-start" }}>
                  {admin && <button className={`switch ${t.enabled ? "on" : ""}`} aria-label={t.enabled ? "Switch off" : "Switch on"} onClick={() => set(a.agent, t.task, { enabled: !t.enabled })} style={{ marginTop: 1 }} />}
                  <span className="job">{t.title}</span></div></td>
                <td className="when">{admin ? <select value={t.every_minutes} onChange={(e) => set(a.agent, t.task, { every_minutes: Number(e.target.value) })} style={{ width: "auto", padding: "3px 8px", fontSize: 12.5 }}>
                  {EVERY.map((m) => <option key={m} value={m}>{every(m)}</option>)}</select> : every(t.every_minutes)}
                  <span>{t.enabled ? `next ${ago(t.next_run_at)}` : "off"}</span></td>
                <td style={{ maxWidth: 340 }}>{t.last_summary || <span className="note">Not run yet</span>}{t.last_run_at && <div className="note mono" style={{ marginTop: 3 }}>{ago(t.last_run_at)}</div>}</td>
                <td style={{ textAlign: "right" }}><Gate skill="auditor.bid_leveling" need={3}><button className="btn ghost small" disabled={busy === `${a.agent}.${t.task}`} onClick={() => run(a.agent, t.task)}><Play size={12} />{busy === `${a.agent}.${t.task}` ? "Working…" : "Run now"}</button></Gate></td>
              </>)}
            </tr>))}</Fragment>);
        })}</tbody>
      </table>
    </div>

    <div className="card">
      <div className="row between" style={{ marginBottom: 16 }}><h2 style={{ margin: 0 }}>Wake-ups today</h2>
        <div className="legend"><span><i style={{ background: "#fff", border: "1.5px solid var(--faint)", borderRadius: 9 }} />schedule</span>
          <span><i style={{ background: "var(--accent)", borderRadius: 9 }} />event</span><span><i style={{ background: "var(--warn)", borderRadius: 9 }} />a person</span>
          <span><i style={{ background: "var(--bad)", borderRadius: 9 }} />failed</span></div></div>
      {wakes.length === 0 && <p className="note">No wake-ups yet today.</p>}
      <ol className="timeline">{wakes.map((w) => {
        const h = `${new Date(w.at).getHours().toString().padStart(2, "0")}:00`; const showHour = h !== lastHour; lastHour = h;
        const failed = /^failed/i.test(w.summary || "");
        return (<Fragment key={w.id}>
          {showHour && <li className="hour">{h}</li>}
          <li className={failed ? "fail" : w.reason}>
            <time>{hhmm(w.at)}</time><span className="spine" aria-hidden="true" />
            <span className="who"><Avatar agent={w.agent} size={22} />{w.agent}</span>
            <span style={{ color: failed ? "var(--bad)" : undefined }}>{w.summary}
              <span className={`why ${w.reason}`}>{w.trigger || WHY[w.reason] || w.reason}</span></span>
            <span className="jobs">{w.job_ids.length ? `${w.job_ids.length} job${w.job_ids.length > 1 ? "s" : ""}` : ""}</span>
          </li></Fragment>);
      })}</ol>
    </div>
  </>);
}
