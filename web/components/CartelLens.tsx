"use client";
import { useState } from "react";
import { pct } from "@/lib/api";
import Label from "./Label";

const FEAT: Record<string, string> = {
  ratio_log_std: "Spread of price ratios (labour lines)", ratio_abs_mean: "Average price gap", share_same_ratio: "Lines at one fixed ratio",
  shared_rare_phrases: "Shared sentences (not from RFQ)", shared_misspellings: "Shared misspellings", same_author: "Same PDF author",
  log_minutes_apart: "Files created close in time", same_phone: "Same phone number", n_labour_lines: "Labour lines compared",
};
const SIG: Record<string, string> = { price_pattern: "price pattern", shared_text: "shared text", document_metadata: "file metadata", contact: "contact details" };

function color(p: number) { return p >= 0.5 ? `rgba(194,65,12,${0.25 + p * 0.6})` : `rgba(31,94,255,${0.06 + p * 0.5})`; }

export default function CartelLens({ env }: { env: any }) {
  const res = env.result;
  const vendors = Array.from(new Set(res.pairs.flatMap((p: any) => p.pair.split("")))).sort() as string[];
  const byPair: Record<string, any> = Object.fromEntries(res.pairs.map((p: any) => [p.pair, p]));
  const [sel, setSel] = useState<string>(res.flagged[0] || res.pairs[0]?.pair);
  const p = byPair[sel];
  const shap = Object.entries<number>(p?.shap || {}).sort((a, b) => Math.abs(b[1]) - Math.abs(a[1])).slice(0, 6);
  const maxS = Math.max(...shap.map(([, v]) => Math.abs(v)), 0.01);
  return (<>
    {res.flagged.length > 0 ? (
      <div className="callout" style={{ marginBottom: 14 }}><b>Bids {res.flagged.map((f: string) => f.split("").join(" and ")).join(", ")}: independence not established.</b>{" "}
        Route to compliance. Do not contact these vendors about it. <span className="pill human">needs a person</span></div>
    ) : <div className="callout info" style={{ marginBottom: 14 }}>No pair shows 2 or more agreeing signals. Nothing to escalate.</div>}
    <div className="grid g-main">
      <div className="card">
        <div className="row between"><h2>Pair matrix</h2><Label kind={env.meta?.label} /></div>
        <p className="note">Probability that two bids were not priced independently. A pair is flagged only if it is 50% or more AND 2+ signal types agree.</p>
        <table style={{ width: "auto" }}><tbody>
          <tr><td /> {vendors.slice(1).map((v) => <th key={v} style={{ textAlign: "center" }}>{v}</th>)}</tr>
          {vendors.slice(0, -1).map((a) => (<tr key={a}><th>{a}</th>{vendors.slice(1).map((b) => {
            if (a >= b) return <td key={b} />;
            const q = byPair[a + b]; const prob = q?.probability ?? 0;
            return <td key={b}><div className={`cell ${sel === a + b ? "sel" : ""}`} style={{ background: color(prob), color: prob > 0.5 ? "#fff" : "#18181b" }}
              onClick={() => setSel(a + b)} title={`${a}–${b}`}>{prob.toFixed(2)}</div></td>;
          })}</tr>))}
        </tbody></table>
        <h3 style={{ marginTop: 18 }}>Tender screens</h3>
        {res.tender_screens && <table><tbody>
          <tr><td>Bid totals spread (highest ÷ lowest)</td><td className="num">{res.tender_screens.spread}×</td></tr>
          <tr><td>Coefficient of variation</td><td className="num">{pct(res.tender_screens.cv, 2)}</td></tr>
          <tr><td>Gap between the two lowest</td><td className="num">{pct(res.tender_screens.gap_two_lowest, 2)}</td></tr>
          <tr><td>Relative distance (lowest vs the rest)</td><td className="num">{res.tender_screens.relative_distance ?? "—"}</td></tr></tbody></table>}
        <p className="note">{res.tender_screens_note} <Label kind="measured" /></p>
      </div>
      {p && <div className="card">
        <div className="row between"><h2>Bids {p.pair[0]} and {p.pair[1]}</h2>{p.flagged ? <span className="pill flag">flagged</span> : <span className="pill ok">not flagged</span>}</div>
        <p style={{ margin: "0 0 10px" }}><span style={{ fontSize: 30, fontWeight: 700 }}>{p.probability >= 0.99 ? "≥99%" : p.probability <= 0.01 ? "≤1%" : pct(p.probability, 0)}</span> <span className="note">not independent (calibrated)</span></p>
        <div className="row" style={{ marginBottom: 12 }}>{Object.keys(SIG).map((k) => <span key={k} className={`pill ${p.evidence.signal_types_agreeing.includes(k) ? "flag" : "demo"}`}>{SIG[k]}</span>)}</div>
        <h3>Price pattern</h3>
        <p className="note">{p.evidence.price.lines_compared} labour lines compared · median ratio {p.evidence.price.median_ratio} · {pct(p.evidence.price.share_within_0_5pct)} of lines within 0.5% of it</p>
        <table><thead><tr><th>Line</th><th className="num">{p.pair[0]}</th><th className="num">{p.pair[1]}</th><th className="num">Ratio</th></tr></thead>
          <tbody>{p.evidence.price.examples.slice(0, 5).map((x: any) => (<tr key={x.code}><td className="mono">{x.code}</td><td className="num">{x.a.toLocaleString("en-IN")}</td><td className="num">{x.b.toLocaleString("en-IN")}</td><td className="num mono">{x.ratio}</td></tr>))}</tbody></table>
        <h3 style={{ marginTop: 14 }}>Shared text</h3>
        {p.evidence.text.shared_sentences.length === 0 && <p className="note">No sentence found in only these two bids.</p>}
        {p.evidence.text.shared_sentences.slice(0, 3).map((s: string, i: number) => (<p key={i} className="quote" dangerouslySetInnerHTML={{ __html:
          s.replace(/</g, "&lt;").replace(new RegExp(`\\b(${(p.evidence.text.shared_misspellings || []).join("|") || "$^"})\\b`, "gi"), '<span class="miss">$1</span>') }} />))}
        {p.evidence.text.shared_misspellings.length > 0 && <p className="note">Same misspellings in both: {p.evidence.text.shared_misspellings.join(", ")}</p>}
        <h3 style={{ marginTop: 14 }}>File metadata</h3>
        <table><tbody>
          <tr><td>Author</td><td className="mono">{p.evidence.metadata.author_a}</td><td className="mono">{p.evidence.metadata.author_b}</td></tr>
          <tr><td>Created</td><td colSpan={2}>{p.evidence.metadata.minutes_apart} minutes apart</td></tr></tbody></table>
        <h3 style={{ marginTop: 14 }}>What pushed the score (SHAP)</h3>
        {shap.map(([k, v]) => (<div key={k} style={{ marginBottom: 6 }}><div className="row between note"><span>{FEAT[k] || k}</span><span className="mono">{v > 0 ? "+" : ""}{v.toFixed(2)}</span></div>
          <div className="bar"><i style={{ width: `${(Math.abs(v) / maxS) * 100}%`, background: v > 0 ? "var(--bad)" : "var(--accent)" }} /></div></div>))}
        <p className="note">Model: LightGBM pair model, ROC-AUC {env.result.model_card?.roc_auc} on synthetic bids <Label kind="synthetic" /></p>
      </div>}
    </div></>);
}
