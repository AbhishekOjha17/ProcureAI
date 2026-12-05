"use client";
import Tip from "./Tip";
import { useState } from "react";
import { api, inr, pct, waitForJob } from "@/lib/api";
import Label from "./Label";
import Delivery from "./Delivery";

export default function OneQuestion({ env, packageId, approvals, messages, onChange }:
  { env: any; packageId: string; approvals: any[]; messages: any[]; onChange: () => Promise<void> }) {
  const res = env.result;
  const [reply, setReply] = useState("");
  const [busy, setBusy] = useState("");
  const [err, setErr] = useState("");
  const pending = approvals.find((a) => a.action === "send_question" && a.status === "pending");
  const sent = approvals.find((a) => a.action === "send_question" && a.status === "approved");
  const vendors = Object.keys(res.p_win);
  const leader = res.leader;
  const q = res.question;
  const vShort = q?.about?.split(":")[0] || "B";

  async function approve() {
    setBusy("Approving…"); setErr("");
    try { await api(`approvals/${pending.id}/approve`, { json: {} }); await new Promise((r) => setTimeout(r, 2500)); await onChange(); }
    catch (e: any) { setErr(e.message); } finally { setBusy(""); }
  }
  async function sendReply(text: string) {
    setBusy("Reading the reply…"); setErr("");
    try {
      const r = await api("inbound/email", { json: { package_id: packageId, vendor_short: vShort, body: text } });
      if (r.job_id) await waitForJob(r.job_id);
      setReply(""); await onChange();
    } catch (e: any) { setErr(e.message); } finally { setBusy(""); }
  }

  return (<div className="grid g-main">
    <div className="card">
      <div className="row between"><h2>Who wins right now? <Tip t="10,000 draws over what we don't know yet: each excluded item takes any price in the range other bidders quoted." /></h2><Label kind="demo" /></div>
      {vendors.map((v) => (<div key={v} style={{ marginBottom: 10 }}>
        <div className="row between"><b>Bid {v}{v === leader ? " · leading" : ""}</b><span className="mono">{pct(res.p_win[v], 1)}</span></div>
        <div className="bar"><i style={{ width: `${res.p_win[v] * 100}%`, background: v === leader ? "var(--ink)" : "#b9b7b0" }} /></div></div>))}
      <p style={{ marginTop: 14 }}>Chance of awarding to the wrong bidder today: <b>{pct(res.p_wrong_award, 1)}</b></p>
      <h3 style={{ marginTop: 18 }}>What is unknown, ranked by how much it matters</h3>
      <table><thead><tr><th>Unknown</th><th className="num">Range</th><th className="num">Wrong-award risk if known</th></tr></thead>
        <tbody>{res.questions_ranked.map((u: any) => (<tr key={u.unknown}><td><span className="mono">{u.unknown}</span><br /><span className="note">{u.description}</span></td>
          <td className="num">{inr(u.range_inr[0])}–{inr(u.range_inr[1])}</td><td className="num">{pct(u.p_wrong_now, 0)} → {pct(u.p_wrong_if_known, 0)}</td></tr>))}
          {res.questions_ranked.length === 0 && <tr><td colSpan={3} className="note">Nothing left to ask</td></tr>}</tbody></table>
      {Object.keys(res.known || {}).length > 0 && <p className="callout info" style={{ marginTop: 12 }}>Confirmed: {Object.entries(res.known).map(([k, v]) => `${k} = ${inr(v as number)}`).join(", ")}</p>}
    </div>
    <div className="card">
      <h2>The one question</h2>
      {q ? (<>
        <p className="note">To {q.to} · drafted by {q.drafted_by}{q.fallback_used ? " (template, no LLM key)" : ""}</p>
        <p className="quote" style={{ whiteSpace: "pre-wrap", fontFamily: "inherit", fontSize: 14 }}>{q.text}</p>
        {pending && <div className="row"><span className="pill human">needs approval</span><button className="btn" onClick={approve} disabled={!!busy}>Approve and send</button></div>}
        {sent && <p><span className="pill ok">sent once</span> <Tip t="Approved. A second click can't send it again." /></p>}
      </>) : <p className="note">No question needed.</p>}
      {res.reply && <div className={`callout ${res.reply.accepted_as_fact ? "info" : "warn"}`} style={{ marginTop: 12 }}>
        <b>Last reply: hedge score {res.reply.hedge?.toFixed(2)}</b> {res.reply.accepted_as_fact ? "accepted as a fact" : "not accepted"}<br />
        <span className="note">{res.reply.hedge_words?.length ? `Hedge words: ${res.reply.hedge_words.join(", ")}. ` : ""}{res.reply.commitment_words?.length ? `Commitment words: ${res.reply.commitment_words.join(", ")}. ` : ""}Next: {res.reply.next}</span></div>}
      <h3 style={{ marginTop: 16 }}>Thread</h3>
      {messages.length === 0 && <p className="note">No messages yet.</p>}
      {messages.map((m, i) => (<p key={i} className="quote" style={{ fontFamily: "inherit", borderColor: m.direction === "in" ? "#d9c9a3" : undefined }}>
        <b>{m.direction === "in" ? "Vendor" : "Us"}</b>{m.hedge != null ? ` · hedge ${Number(m.hedge).toFixed(2)}` : ""}{m.direction === "out" && <Delivery d={m.delivery} to={m.to_email} note={m.delivery_note} />}<br />{m.body}</p>))}
      {sent && <>
        <h3 style={{ marginTop: 16 }}>Paste the vendor's reply</h3>
        <textarea value={reply} onChange={(e) => setReply(e.target.value)} placeholder="Paste the email reply here" />
        <div className="row" style={{ marginTop: 8 }}>
          <button className="btn" disabled={!reply || !!busy} onClick={() => sendReply(reply)}>Read reply</button>
          <button className="btn ghost small" onClick={() => setReply("We will try to include it, should be fine.")}>Example: soft</button>
          <button className="btn ghost small" onClick={() => setReply("Confirmed in writing: testing and commissioning is extra at INR 3,40,000.")}>Example: firm</button>
        </div></>}
      {busy && <p className="note">{busy}</p>}{err && <p className="err">{err}</p>}
    </div>
  </div>);
}
