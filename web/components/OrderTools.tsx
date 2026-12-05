"use client";
import Gate from "./Gate";
import RecordTrail from "./RecordTrail";
import Link from "next/link";
import { useEffect, useState } from "react";
import { api, runSkill } from "@/lib/api";
import Label from "./Label";
import Tip from "./Tip";
import { ago } from "@/lib/agents";
import Delivery from "./Delivery";

const host = (u: string) => { try { return new URL(u).hostname.replace(/^www\./, ""); } catch { return u; } };

// Latest result of a skill that agents run on a schedule; "Run now" only when there is none yet.
function useLatest(skill: string) {
  const [d, setD] = useState<any>(null);
  const [err, setErr] = useState("");
  const load = () => api(`skills/${skill}/latest`).then(setD).catch((e) => setErr(e.message));
  useEffect(() => { load(); }, []);  // eslint-disable-line react-hooks/exhaustive-deps
  const runNow = async () => { try { await runSkill(skill, {}); await load(); } catch (e: any) { setErr(e.message); } };
  return { env: d?.output, meta: d, err, runNow };
}
const by = (s?: string) => (s || "").startsWith("agent:") ? s!.slice(6) : "a person";
const DAY = 86400e3;
const fmt = (iso: string) => new Date(iso).toLocaleDateString("en-IN", { day: "numeric", month: "short" });

// Honest arrival ranges: P10-P90 band, P50 dot, the vendor's promise, and the date we need it.
export function LeadTimes() {
  const { env, meta, err, runNow } = useLatest("tracker.lead_time");
  const orders = env?.result?.orders || [];
  const dates = orders.flatMap((o: any) => [o.p10, o.p90, o.need_by, o.promised]).map((x: string) => new Date(x).getTime());
  const lo = dates.length ? Math.min(...dates) - 2 * DAY : 0, hi = dates.length ? Math.max(...dates) + 2 * DAY : 1;
  const X = (iso: string) => `${(100 * (new Date(iso).getTime() - lo)) / (hi - lo)}%`;
  return (<div className="card mb">
    <div className="row between" style={{ marginBottom: 12 }}><h2 style={{ margin: 0 }}>When will it really arrive? <Tip t="Monte Carlo over each vendor's past deliveries (synthetic history), adjusted for live signals like a hedged reply. Band = P10 to P90, dot = P50." /></h2>
      <div className="row"><Label kind="simulated" />{meta?.finished_at && <span className="note">by {by(meta.started_by)}, {ago(meta.finished_at)}</span>}
        {!env && <button className="btn small" onClick={runNow}>Run now</button>}</div></div>
    {err && <p className="err">{err}</p>}
    <div className="legend" style={{ margin: "8px 0 4px" }}><span><i style={{ background: "var(--accent-3)" }} />likely range</span><span><i style={{ background: "var(--accent)" }} />most likely</span>
      <span><i style={{ background: "#9aa1ab" }} />promised</span><span><i style={{ background: "var(--bad)" }} />needed by</span></div>
    {orders.map((o: any) => (<div key={o.po_id} className="row" style={{ gap: 14, padding: "10px 0", borderTop: "1px solid var(--line)", flexWrap: "nowrap" }}>
      <div style={{ width: 190, flex: "none" }}><b style={{ fontWeight: 600 }}>{o.item.split(",")[0]}</b><div className="note">{o.vendor}, {o.history_rows} past deliveries</div></div>
      <div style={{ position: "relative", height: 34, flex: 1 }} title={o.history_note || ""}>
        <div style={{ position: "absolute", top: 13, height: 8, left: X(o.p10), width: `calc(${X(o.p90)} - ${X(o.p10)})`, background: "var(--accent-3)", borderRadius: 9 }} />
        <div style={{ position: "absolute", top: 11, width: 12, height: 12, marginLeft: -6, left: X(o.p50), background: "var(--accent)", borderRadius: 9, border: "2px solid #fff" }} title={`P50 ${fmt(o.p50)}`} />
        <div style={{ position: "absolute", top: 6, height: 22, width: 2, left: X(o.promised), background: "#9aa1ab" }} title={`promised ${fmt(o.promised)}`} />
        <div style={{ position: "absolute", top: 2, height: 30, width: 2, left: X(o.need_by), background: "var(--bad)" }} title={`needed by ${fmt(o.need_by)}`} />
        <span className="note" style={{ position: "absolute", top: 24, left: X(o.p10), fontSize: 11 }}>{fmt(o.p10)}</span>
        <span className="note" style={{ position: "absolute", top: 24, left: X(o.p90), fontSize: 11, transform: "translateX(-100%)" }}>{fmt(o.p90)}</span>
      </div>
      <div style={{ width: 92, textAlign: "right", flex: "none" }}><div className={o.p_late > 0.5 ? "err" : "note"} style={{ fontWeight: 600, fontSize: 15 }}>{Math.round(o.p_late * 100)}%</div>
        <div className="note" style={{ fontSize: 11 }}>chance late</div></div>
    </div>))}
    {orders[0]?.coverage_p10_p90 != null && <p className="note" style={{ marginBottom: 0 }}>Check: {Math.round(orders[0].coverage_p10_p90 * 100)}% of past deliveries fell inside their band (aim: 80%).</p>}
  </div>);
}

// Critical path: which late order would move the project end date.
export function CriticalPath() {
  const { env, meta, err, runNow } = useLatest("tracker.critical_items");
  const r = env?.result;
  return (<div className="card mb">
    <div className="row between" style={{ marginBottom: 12 }}><h2 style={{ margin: 0 }}>Which orders can't slip? <Tip t="Critical path over the project schedule. Slack = days an order can be late before the whole project ends later." /></h2>
      <div className="row"><Label kind="demo" />{meta?.finished_at && <span className="note">by {by(meta.started_by)}, {ago(meta.finished_at)}</span>}
        {!r && <button className="btn small" onClick={runNow}>Run now</button>}</div></div>
    {err && <p className="err">{err}</p>}
    {r?.activities?.length > 0 && (<>
      <p className="note">{r.project_days} days. Critical path: {r.critical_path.map((c: string) => r.activities.find((a: any) => a.code === c)?.name).join(" → ")}</p>
      <table><thead><tr><th>Order</th><th className="num">Slack</th><th className="num">Expected late</th><th className="num">Project end moves</th></tr></thead>
        <tbody>{r.orders.map((o: any) => (<tr key={o.po_id}><td><b style={{ fontWeight: 600 }}>{o.item}</b> <span className="note">{o.vendor}</span>{o.on_critical_path && <span className="pill flag" style={{ marginLeft: 8 }}>On the critical path</span>}</td>
          <td className="num">{o.slack_days} d</td><td className="num">{Math.round(o.expected_late_days)} d</td>
          <td className="num"><b style={{ color: o.moves_project_end_by_days > 0 ? "var(--bad)" : undefined }}>{o.moves_project_end_by_days > 0 ? `+${Math.round(o.moves_project_end_by_days)} days` : "—"}</b></td></tr>))}</tbody></table>
    </>)}
  </div>);
}

// One order: draft a follow-up email (needs approval), find alternatives, check a price-rise claim.
export function OrderPanel({ po, onClose }: { po: any; onClose: () => void }) {
  const [busy, setBusy] = useState<Record<string, boolean>>({});   // one flag per column
  const [err, setErr] = useState("");
  const [mail, setMail] = useState<any>(null);
  const [alts, setAlts] = useState<any>(null);
  const [price, setPrice] = useState<any>(null);
  const [claim, setClaim] = useState("8");
  const [index, setIndex] = useState("copper");
  const [msgs, setMsgs] = useState<any[]>([]);
  const loadMsgs = () => api(`vendor-messages?po_id=${po.id}`).then(setMsgs).catch(() => {});
  useEffect(() => { loadMsgs(); }, [po.id]);  // eslint-disable-line react-hooks/exhaustive-deps

  async function go(what: string, fn: () => Promise<void>) {
    setBusy((b) => ({ ...b, [what]: true })); setErr("");
    try { await fn(); } catch (e: any) { setErr(e.message); } finally { setBusy((b) => ({ ...b, [what]: false })); }
  }
  return (<div className="card mb" style={{ boxShadow: "inset 0 0 0 1.5px var(--ink), var(--shadow)" }}>
    <div className="row between" style={{ marginBottom: 8 }}><h2 style={{ margin: 0 }}>{po.item} <span className="note" style={{ fontWeight: 400 }}>{po.vendor || `Bid ${po.short}`}</span></h2><button className="btn ghost small" onClick={onClose}>Close</button></div>
    {err && <p className="err">{err}</p>}
    <div className="grid g3" style={{ marginTop: 10 }}>
      <div>
        <h3>Chase the vendor</h3>
        <div className="row"><Gate skill="tracker.followups"><button className="btn small" disabled={busy.mail} onClick={() => go("mail", async () => setMail(await runSkill("tracker.followups", { po_id: po.id, tone: "polite" })))}>Draft polite</button></Gate>
          <button className="btn ghost small" disabled={busy.mail} onClick={() => go("mail", async () => setMail(await runSkill("tracker.followups", { po_id: po.id, tone: "firm" })))}>Draft firm</button></div>
        {busy.mail && <p className="note">Drafting…</p>}
        {mail && (<div className="callout info" style={{ marginTop: 8 }}>
          <div className="note">To {mail.env.result.to || "(no email on file)"}, {mail.env.result.will_send ? "will really be emailed" : "will be simulated"}</div>
          <b>{mail.env.result.subject}</b><p style={{ whiteSpace: "pre-wrap", margin: "6px 0" }}>{mail.env.result.text}</p>
          <p className="note" style={{ marginBottom: 0 }}>Nothing is sent yet. <Link href="/today" style={{ color: "var(--accent)", fontWeight: 500 }}>Approve it on the Command center</Link> and it goes out once.</p></div>)}
        <RecordTrail poId={po.id} />
        {msgs.length > 0 && <><h3 style={{ marginTop: 12 }}>Messages</h3>{msgs.slice(0, 4).map((m) => (<div key={m.id} className="note" style={{ marginBottom: 6 }}>
          <b>{m.direction === "in" ? "Vendor" : "Us"}</b>{m.direction === "out" && <Delivery d={m.delivery} to={m.to_email} note={m.delivery_note} />} <span className="mono">{String(m.at).slice(0, 16).replace("T", " ")}</span><br />{String(m.body).slice(0, 160)}</div>))}</>}
      </div>
      <div>
        <h3>Find an alternative <Label kind="sourced" /></h3>
        <Gate skill="tracker.alternatives"><button className="btn small" disabled={busy.alts} onClick={() => go("alts", async () => setAlts((await runSkill("tracker.alternatives", { po_id: po.id })).env))}>{busy.alts ? "Searching…" : "Search the web"}</button></Gate>
        {alts?.result?.configured === false && <p className="note">Needs TAVILY_API_KEY in api/.env.</p>}
        {alts?.result?.options?.map((o: any, i: number) => (<div key={i} className="note" style={{ marginTop: 8 }}><b>{o.maker} {o.model}</b><br />{o.key_specs}<br />
          <a href={o.source_url} target="_blank" rel="noreferrer">{host(o.source_url)}</a></div>))}
        {alts?.result?.options && <p className="note"><span className="pill human">An engineer must confirm.</span> {alts.reason}</p>}
      </div>
      <div>
        <h3>Check a price-rise claim <Tip t="Compares the vendor's claim with a public producer price index (US FRED)." /> <Label kind="measured" /></h3>
        <div className="row" style={{ flexWrap: "nowrap" }}><input value={claim} inputMode="decimal" aria-label="Claimed rise in percent" onChange={(e) => setClaim(e.target.value)} style={{ width: 64 }} /> %
          <select value={index} aria-label="Price index" onChange={(e) => setIndex(e.target.value)} style={{ width: "auto", flex: 1 }}>{["switchgear", "copper", "aluminium", "steel"].map((k) => <option key={k}>{k}</option>)}</select>
          <button className="btn small" disabled={busy.price} onClick={() => go("price", async () => setPrice((await runSkill("tracker.price_check", { claimed_increase_pct: Number(claim), index, months: 6, po_id: po.id })).env))}>{busy.price ? "Checking…" : "Check"}</button></div>
        {price?.result?.configured === false && <p className="note">Needs FRED_API_KEY in api/.env (free).</p>}
        {price?.result?.verdict && (<div className={`callout ${price.result.flagged ? "warn" : "info"}`} style={{ marginTop: 8 }}>{price.result.verdict}
          <div className="note">{price.result.series_title} ({price.result.series_id}), {price.result.from?.date} → {price.result.to?.date}. Worked out in: {price.result.computed_in === "sandbox" ? "E2B sandbox" : "our server"}.</div></div>)}
        {price?.reason && !price.result?.verdict && <p className="note">{price.reason}</p>}
      </div>
    </div>
  </div>);
}
