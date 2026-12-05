"use client";
import Tip from "./Tip";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";

const LV = ["Off", "View", "Run", "Run + approve"];
const BG = ["#f1f0ec", "#e8efff", "#d7e3ff", "#18181b"];

export default function Admin() {
  const [d, setD] = useState<any>(null); const [err, setErr] = useState(""); const [log, setLog] = useState<string[]>([]);
  useEffect(() => { api("admin/access").then(setD).catch((e) => setErr(e.message)); }, []);
  if (err) return <><h1>Admin</h1><p className="err">{err} (log in as admin@countercheck.demo)</p></>;
  if (!d) return <p className="note">Loading…</p>;
  const lvl = (r: string, s: string) => d.grid.find((g: any) => g.role_id === r && g.skill_id === s)?.level ?? 0;
  async function cycle(role: any, skill: any) {
    const next = (lvl(role.id, skill.id) + 1) % 4;
    try {
      await api(`admin/access/${role.id}/${skill.id}`, { method: "PUT", json: { level: next } });
      setD({ ...d, grid: [...d.grid.filter((g: any) => !(g.role_id === role.id && g.skill_id === skill.id)), { role_id: role.id, skill_id: skill.id, level: next }] });
      setLog([`${role.name} · ${skill.id} → ${LV[next]} (written to the ledger)`, ...log]);
    } catch (e: any) { setErr(e.message); }
  }
  return (<>
    <h1>Access <Tip t="Who may run which skill. An agent never gets more access than the person or key that started it. Click a cell to change it." /></h1><p className="sub">Role × skill</p>
    <div className="card" style={{ overflowX: "auto" }}><table><thead><tr><th>Skill</th>{d.roles.map((r: any) => <th key={r.id} style={{ textAlign: "center" }}>{r.name}</th>)}</tr></thead>
      <tbody>{d.skills.map((s: any) => (<tr key={s.id}><td><span className="mono">{s.id}</span>{s.status === "stub" && <span className="pill stub" style={{ marginLeft: 6 }}>stub</span>}</td>
        {d.roles.map((r: any) => { const l = lvl(r.id, s.id); return (<td key={r.id} style={{ textAlign: "center" }}>
          <button onClick={() => cycle(r, s)} style={{ border: 0, borderRadius: 6, padding: "5px 8px", minWidth: 96, cursor: "pointer", background: BG[l], color: l === 3 ? "#fff" : "#18181b", font: "inherit", fontSize: 13 }}>{LV[l]}</button></td>); })}</tr>))}</tbody></table></div>
    <div className="grid g2" style={{ marginTop: 14 }}>
      <div className="card"><h2>Data scopes</h2><table><tbody>{d.scopes.map((s: any, i: number) => (<tr key={i}><td>{d.roles.find((r: any) => r.id === s.role_id)?.name}</td><td className="mono">{s.scope}</td><td>{s.value}</td></tr>))}</tbody></table></div>
      <div className="card"><h2>Changes this session</h2>{log.length === 0 && <p className="note">None yet.</p>}{log.map((l, i) => <p key={i} className="mono">{l}</p>)}</div>
    </div></>);
}
