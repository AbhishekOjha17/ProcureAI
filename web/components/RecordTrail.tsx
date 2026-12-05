"use client";
// One order's trail across systems: bid line → PO → goods receipts → invoice → emails. Every link shows why it was made.
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import Gate from "./Gate";
import Tip from "./Tip";

const STAGE: Record<string, string> = { bid_line: "Bid line", goods_receipt: "Goods receipt", invoice: "Invoice", vendor_message: "Email" };

export default function RecordTrail({ poId }: { poId: string }) {
  const [t, setT] = useState<any>(null);
  const [err, setErr] = useState("");
  const load = () => api(`records/trail/${poId}`).then(setT).catch((e) => setErr(e.message));
  useEffect(() => { load(); }, [poId]);  // eslint-disable-line react-hooks/exhaustive-deps
  async function decide(id: string, d: "confirm" | "reject") {
    try { await api(`records/links/${id}/${d}`, { method: "POST" }); await load(); } catch (e: any) { setErr(e.message); }
  }
  if (err) return <p className="err">{err}</p>;
  if (!t) return <p className="note">Loading trail…</p>;
  return (<div>
    <h3 style={{ marginTop: 12 }}>Record trail <span className="mono">{t.po.ref}</span> <Tip t="The same item, matched across systems that share no key: exact keys first, then hard spec facts (rating, poles, material), then text, then an LLM only for unclear pairs. Conflicting facts never auto-link." /></h3>
    <div className="row note" style={{ gap: 14, marginBottom: 6 }}><span>ordered {t.ordered_qty}</span><span>received {t.received_qty}</span><span>invoiced {t.invoiced_qty}</span>
      {t.missing?.length > 0 && <span className="err">missing: {t.missing.join(", ")}</span>}</div>
    <ul className="trail">{t.chain.map((h: any) => (<li key={h.link_id} className={h.status}>
      <div className="row between"><b>{STAGE[h.stage] || h.stage}</b>
        <span className={`pill ${h.status === "needs_review" ? "human" : h.status === "rejected" ? "flag" : "ok"}`}>{h.status === "needs_review" ? "check" : h.status} · {Math.round(h.confidence * 100)}%</span></div>
      <div style={{ fontSize: 12.5 }}>{h.record.title}</div>
      <div className="note" style={{ fontSize: 11.5 }}>{h.reasons.slice(0, 4).join(" · ")}</div>
      {h.status === "needs_review" && <div className="row" style={{ marginTop: 4 }}>
        <Gate skill="records.link"><button className="btn small" onClick={() => decide(h.link_id, "confirm")}>Same item</button></Gate>
        <Gate skill="records.link"><button className="btn ghost small" onClick={() => decide(h.link_id, "reject")}>Not the same</button></Gate></div>}
    </li>))}</ul>
  </div>);
}
