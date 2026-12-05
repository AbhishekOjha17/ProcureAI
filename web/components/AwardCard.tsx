"use client";
// Award card: every Auditor check for this package in one place, with one recommendation.
// Each cell opens the tab that holds its evidence. Asking for approval creates an award approval;
// approving it creates the purchase order that Tracker then watches.
import Link from "next/link";
import { useState } from "react";
import { runSkill } from "@/lib/api";
import { inr } from "@/lib/agents";
import Gate from "./Gate";

type Tab = "cartel" | "question" | "level" | "spec" | "vendors";
const TONE: Record<string, { c: string; word: string }> = {
  recommend: { c: "#7ee2a8", word: "Recommended" }, hold: { c: "#ffc56b", word: "Hold" },
  do_not_award: { c: "#ff8a5c", word: "Do not award yet" }, override: { c: "#ffc56b", word: "Override" },
  no_data: { c: "#9aa1ab", word: "No data" },
};
const range = (r: number[]) => inr(r[0]) === inr(r[1]) ? inr(r[0]) : `${inr(r[0])} to ${inr(r[1])}`;
const fmtD = (iso?: string | null) => iso ? new Date(iso).toLocaleDateString("en-IN", { day: "numeric", month: "short" }) : "—";

export default function AwardCard({ packageId, env, approvals, go, onChange }:
  { packageId: string; env: any; approvals: any[]; go: (t: Tab) => void; onChange: () => void }) {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [other, setOther] = useState("");
  const [why, setWhy] = useState("");
  const r = env?.result;
  const pending = approvals.find((a) => a.action === "award" && a.status === "pending");
  const done = approvals.find((a) => a.action === "award" && a.status === "approved");
  async function call(input: any) {
    setBusy(true); setErr("");
    try { await runSkill("auditor.award", { package_id: packageId, ...input }); onChange(); }
    catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  }
  if (!r) return (<div className="card"><p className="note">No award card yet. It is built at the end of every check.</p>
    <button className="btn" onClick={() => call({})} disabled={busy}>{busy ? "Building…" : "Build the award card"}</button></div>);
  const tone = TONE[r.status] || TONE.no_data;
  const pick = r.rows?.find((x: any) => x.short === r.pick);
  const cell = (t: Tab, children: React.ReactNode, title: string) => (
    <button onClick={() => go(t)} title={`${title}: open the evidence`} style={{ all: "unset", cursor: "pointer", display: "block" }}>{children}</button>);
  return (<>
    <div className="card dark mb" style={{ padding: "26px 28px" }}>
      <div className="row between" style={{ alignItems: "flex-start", gap: 24 }}>
        <div style={{ minWidth: 0 }}>
          <div style={{ color: tone.c, fontWeight: 600, fontSize: 13 }}>{tone.word}</div>
          <div style={{ fontSize: 22, fontWeight: 600, letterSpacing: "-0.01em", marginTop: 6 }}>{r.headline}</div>
          {pick && <div style={{ color: "#c9ccd2", marginTop: 8 }}>Leveled total {range(pick.range)}
            {pick.delivery?.promised && <>. Delivery {fmtD(pick.delivery.promised)} against need-by {fmtD(pick.delivery.need_by)}</>}</div>}
          {r.missing_checks?.length > 0 && <div style={{ color: "#9ba1aa", marginTop: 8, fontSize: 12.5 }}>Not run yet: {r.missing_checks.join(", ")}. The card uses what exists.</div>}
        </div>
        <div style={{ flex: "none", textAlign: "right" }}>
          {done ? <><div style={{ color: "#7ee2a8", fontWeight: 600 }}>Awarded</div><Link className="btn light small" href="/orders" style={{ marginTop: 8 }}>Order created, Tracker is watching</Link></>
            : pending ? <><div style={{ color: "#ffc56b", fontWeight: 600 }}>Waiting for approval</div><Link className="btn light small" href="/" style={{ marginTop: 8 }}>Approve in Command center</Link></>
            : r.pick && r.status !== "do_not_award" ? <Gate skill="auditor.award"><button className="btn light" onClick={() => call({ propose: true })} disabled={busy}>
                {busy ? "Asking…" : r.status === "hold" ? "Ask approval anyway" : "Ask approval to award"}</button></Gate> : null}
        </div>
      </div>
    </div>
    {err && <p className="err">{err}</p>}

    <div className="card mb">
      <table><thead><tr><th>Bid</th><th>Leveled total</th><th>Spec</th><th>Collusion</th><th>Public record</th><th>Delivery vs need-by</th><th>Verdict</th></tr></thead>
        <tbody>{r.rows.map((x: any) => (<tr key={x.short} style={x.short === r.pick ? { background: "#f7f8fa" } : undefined}>
          <td><b style={{ fontWeight: 600 }}>Bid {x.short}</b><div className="note">{x.vendor}</div></td>
          <td>{cell("level", <><span className="fig">{range(x.range)}</span>{x.excluded_items > 0 && <div className="note" style={{ color: "var(--warn)" }}>{x.excluded_items} item{x.excluded_items > 1 ? "s" : ""} priced by us</div>}</>, "Leveling")}</td>
          <td>{cell("spec", x.spec.fails.length ? <span style={{ color: "var(--bad)" }}>Fails {x.spec.fails.map((f: any) => f.clause).join(", ")}</span>
            : x.spec.excluded.length ? <span style={{ color: "var(--warn)" }}>Excludes {x.spec.excluded.join(", ")}</span> : x.spec.summary ? "Meets spec" : <span className="note">Not checked</span>, "Spec compliance")}</td>
          <td>{cell("cartel", x.collusion.flagged ? <span style={{ color: "var(--bad)" }}>Flagged {x.collusion.pairs.join(", ")}</span> : "No signal", "Cartel Lens")}</td>
          <td>{cell("vendors", x.record.checked ? <span style={{ color: x.record.red_flag ? "var(--bad)" : undefined }}>{x.record.red_flag ? "Red flag" : x.record.text}</span>
            : <span className="note">Not checked</span>, "Track record")}</td>
          <td>{cell("spec", x.delivery.promised ? <><span className="fig">{fmtD(x.delivery.promised)}</span>
            {x.delivery.late_days != null && <div className="note" style={{ color: x.delivery.late_days > 0 ? "var(--bad)" : "var(--good)" }}>
              {x.delivery.late_days > 0 ? `${x.delivery.late_days} days after need-by` : x.delivery.late_days === 0 ? "on the need-by day" : `${-x.delivery.late_days} days spare`}</div>}</>
            : <span className="note">{x.delivery.status === "no delivery clause in the spec" ? "No promise found" : x.delivery.status.replace(/_/g, " ")}</span>, "Delivery clause")}</td>
          <td>{x.eligible ? <span style={{ color: "var(--good)", fontWeight: 600 }}>{x.short === r.pick ? "Pick" : "Passes"}</span>
            : <span style={{ color: "var(--bad)" }}>Out: {x.why_out.join("; ")}</span>}</td>
        </tr>))}</tbody></table>
      <p className="note" style={{ margin: "10px 0 0" }}>Click any cell to open its evidence.</p>
    </div>

    {r.question && <div className="card mb">
      <div className="row between"><h2 style={{ margin: 0 }}>Open question</h2><button className="btn small ghost" onClick={() => go("question")}>Open One Question</button></div>
      <p style={{ margin: "12px 0 6px" }}>To <b style={{ fontWeight: 600 }}>{r.question.to}</b>, about <span className="mono">{r.question.about}</span>
        {r.question.range && <> (we estimate {inr(r.question.range[0])} to {inr(r.question.range[1])})</>}</p>
      <p className="note" style={{ margin: 0 }}>{r.question.flip}</p>
    </div>}

    {!done && !pending && <Gate skill="auditor.award"><div className="card">
      <h2>Award a different bid</h2>
      <div className="row" style={{ gap: 10, flexWrap: "wrap" }}>
        <select value={other} onChange={(e) => setOther(e.target.value)} style={{ width: 160 }}><option value="">Pick a bid</option>
          {r.rows.map((x: any) => <option key={x.short} value={x.short}>Bid {x.short}</option>)}</select>
        <input placeholder="Why (goes on the record)" value={why} onChange={(e) => setWhy(e.target.value)} style={{ flex: 1, minWidth: 220 }} />
        <button className="btn ghost" disabled={!other || !why.trim() || busy} onClick={() => call({ propose: true, vendor: other, reason: why })}>Ask approval</button>
      </div></div></Gate>}
  </>);
}
