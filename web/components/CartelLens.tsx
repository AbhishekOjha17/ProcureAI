"use client";
import Tip from "./Tip";
import { useState } from "react";
import { pct } from "@/lib/api";
import Label from "./Label";

const FEAT: Record<string, string> = {
  ratio_log_std: "Spread of price ratios (labour lines)", ratio_abs_mean: "Average price gap", share_same_ratio: "Lines at one fixed ratio",
  shared_rare_phrases: "Shared sentences (not from RFQ)", shared_misspellings: "Shared misspellings", same_author: "Same PDF author",
  log_minutes_apart: "Files created close in time", same_phone: "Same phone number", n_labour_lines: "Labour lines compared",
};
const SIG: Record<string, string> = { price_pattern: "Price pattern", shared_text: "Shared text", document_metadata: "File metadata", contact: "Contact details" };

function color(p: number) { return p >= 0.5 ? `rgba(194,65,12,${0.25 + p * 0.6})` : `rgba(31,94,255,${0.06 + p * 0.5})`; }
const both = (pair: string) => pair.split("").join(" and ");

export default function CartelLens({ env }: { env: any }) {
  const res = env.result;
  const vendors = Array.from(new Set(res.pairs.flatMap((p: any) => p.pair.split("")))).sort() as string[];
  const byPair: Record<string, any> = Object.fromEntries(res.pairs.map((p: any) => [p.pair, p]));
  const [sel, setSel] = useState<string>(res.flagged[0] || res.pairs[0]?.pair);
  const p = byPair[sel];
  const shap = Object.entries<number>(p?.shap || {}).sort((a, b) => Math.abs(b[1]) - Math.abs(a[1])).slice(0, 6);
  const maxS = Math.max(...shap.map(([, v]) => Math.abs(v)), 0.01);
  const sorted = [...res.pairs].sort((a: any, b: any) => b.probability - a.probability);
  const ts = res.tender_screens;
  return (<>
    {res.flagged.length > 0 ? (
      <div className="callout mb"><b>Bids {res.flagged.map(both).join(", ")}: independence not established.</b>{" "}
        Route to compliance. Do not contact these vendors about it. <span className="pill human">Needs a person</span></div>
    ) : <div className="callout info mb">No pair shows 2 or more agreeing signals. Nothing to escalate.</div>}

    <div className="grid g-11 mb" style={{ alignItems: "start" }}>
      <div className="stack">
        <div className="card">
          <div className="row between"><h2>Who bid together <Tip t="Each circle is a bid. Lines join every pair; a thick red line means the pair looks written together. Click a line or a row." /></h2><Label kind={env.meta?.label} /></div>
          <Network vendors={vendors} byPair={byPair} sel={sel} onSel={setSel} />
          <table className="pairs" style={{ marginTop: 18 }}>
            <thead><tr><th>Pair</th><th>How alike</th><th className="num">Score</th></tr></thead>
            <tbody>{sorted.map((q: any) => (<tr key={q.pair} className={q.pair === sel ? "sel" : undefined} onClick={() => setSel(q.pair)}>
              <td>{both(q.pair)}</td>
              <td style={{ width: "45%" }}><div className="bar"><i style={{ width: `${Math.max(q.probability * 100, 1)}%`, background: q.flagged ? "var(--bad)" : "#c2c7cf" }} /></div></td>
              <td className="num" style={{ color: q.flagged ? "var(--bad)" : undefined }}>{q.probability.toFixed(2)}</td></tr>))}</tbody>
          </table>
        </div>
        <div className="card">
          <h2>Pair matrix <Tip t="Chance two bids were not priced independently. Flagged only at 50%+ AND when 2+ kinds of evidence agree." /></h2>
          <table style={{ width: "auto" }}><tbody>
            <tr><td />{vendors.slice(1).map((v) => <th key={v} style={{ textAlign: "center", padding: "0 0 8px" }}>{v}</th>)}</tr>
            {vendors.slice(0, -1).map((a) => (<tr key={a}><th style={{ padding: "0 12px 0 0", border: 0 }}>{a}</th>{vendors.slice(1).map((b) => {
              if (a >= b) return <td key={b} style={{ border: 0, padding: 4 }} />;
              const q = byPair[a + b]; const prob = q?.probability ?? 0;
              return <td key={b} style={{ border: 0, padding: 4 }}><div className={`cell ${sel === a + b ? "sel" : ""}`} style={{ background: color(prob), color: prob > 0.5 ? "#fff" : "#18181b" }}
                onClick={() => setSel(a + b)} title={`${a} and ${b}`}>{prob.toFixed(2)}</div></td>;
            })}</tr>))}
          </tbody></table>
        </div>
      </div>

      {p && <div className="card">
        <div className="row between"><h2 style={{ margin: 0 }}>Bids {p.pair[0]} and {p.pair[1]}</h2>{p.flagged ? <span className="pill flag">Flagged</span> : <span className="pill ok">Not flagged</span>}</div>
        <div className="row" style={{ alignItems: "baseline", gap: 12, marginTop: 14 }}>
          <span className="fig" style={{ fontSize: 44, letterSpacing: "-0.04em", lineHeight: 1, color: p.flagged ? "var(--bad)" : "var(--ink)" }}>{p.probability >= 0.99 ? "≥99%" : p.probability <= 0.01 ? "≤1%" : pct(p.probability, 0)}</span>
          <span className="note">likely not independent, calibrated</span></div>
        <div className="signals">{Object.keys(SIG).map((k) => { const on = p.evidence.signal_types_agreeing.includes(k);
          return <div key={k}><b>{SIG[k]}</b><span className={on ? "found" : "none"}>{on ? "found" : "nothing"}</span></div>; })}</div>

        <div className="sec-h" style={{ marginTop: 0 }}>Price pattern</div>
        <p className="note" style={{ margin: "0 0 10px" }}>{p.evidence.price.lines_compared} labour lines compared. Median ratio <span className="mono">{p.evidence.price.median_ratio}</span>; {pct(p.evidence.price.share_within_0_5pct)} of lines within 0.5% of it.</p>
        <table><thead><tr><th>Line</th><th className="num">{p.pair[0]} (₹)</th><th className="num">{p.pair[1]} (₹)</th><th className="num">Ratio</th></tr></thead>
          <tbody>{p.evidence.price.examples.slice(0, 5).map((x: any) => (<tr key={x.code}><td className="mono">{x.code}</td><td className="num">{x.a.toLocaleString("en-IN")}</td><td className="num">{x.b.toLocaleString("en-IN")}</td><td className="num">{x.ratio}</td></tr>))}</tbody></table>

        <div className="sec-h">Shared text</div>
        {p.evidence.text.shared_sentences.length === 0 && <p className="note" style={{ margin: "0 0 8px" }}>No copied sentences.</p>}
        {p.evidence.text.shared_sentences.slice(0, 3).map((s: string, i: number) => (<p key={i} className="quote" dangerouslySetInnerHTML={{ __html:
          s.replace(/</g, "&lt;").replace(new RegExp(`\\b(${(p.evidence.text.shared_misspellings || []).join("|") || "$^"})\\b`, "gi"), '<span class="miss">$1</span>') }} />))}
        {p.evidence.text.shared_misspellings.length > 0 && <><p className="note" style={{ margin: "0 0 8px" }}>Same misspellings in both bids:</p>
          <div className="typos">{p.evidence.text.shared_misspellings.map((w: string) => <span key={w}>{w}</span>)}</div></>}

        <div className="sec-h">File metadata</div>
        <table><thead><tr><th /><th>Bid {p.pair[0]}</th><th>Bid {p.pair[1]}</th></tr></thead><tbody>
          <tr><td className="note">Author</td><td className="mono">{p.evidence.metadata.author_a}</td>
            <td className="mono" style={{ color: p.evidence.metadata.author_a && p.evidence.metadata.author_a === p.evidence.metadata.author_b ? "var(--bad)" : undefined }}>{p.evidence.metadata.author_b}</td></tr>
          <tr><td className="note">Created</td><td colSpan={2}>{p.evidence.metadata.minutes_apart} minutes apart</td></tr></tbody></table>

        <div className="sec-h">What pushed the score <Tip t="SHAP: how much each signal moved this pair's score." /></div>
        {shap.map(([k, v]) => (<div key={k} style={{ display: "grid", gridTemplateColumns: "minmax(0, 200px) 1fr 52px", gap: 12, alignItems: "center", padding: "5px 0" }}>
          <span style={{ fontSize: 13 }}>{FEAT[k] || k}</span>
          <div className="bar" style={{ height: 10 }}><i style={{ width: `${(Math.abs(v) / maxS) * 100}%`, background: v > 0 ? "var(--bad)" : "var(--accent)" }} /></div>
          <span className="mono" style={{ textAlign: "right" }}>{v > 0 ? "+" : ""}{v.toFixed(2)}</span></div>))}
        <p className="note" style={{ marginBottom: 0, marginTop: 14 }}>LightGBM pair model, ROC-AUC {env.result.model_card?.roc_auc} on synthetic bids. <Label kind="synthetic" /></p>
      </div>}
    </div>

    {ts && <div className="card dark">
      <div className="row between"><h2>Tender screens</h2><Label kind="measured" /></div>
      <div className="stats" style={{ marginTop: 6 }}>
        <div><span className="l">Totals spread, highest ÷ lowest</span><span className="n fig">{ts.spread}×</span></div>
        <div><span className="l">Coefficient of variation</span><span className="n fig">{pct(ts.cv, 2)}</span></div>
        <div><span className="l">Gap between the two lowest</span><span className="n fig">{pct(ts.gap_two_lowest, 2)}</span></div>
        <div><span className="l">Lowest vs the rest</span><span className="n fig">{ts.relative_distance ?? "—"}</span></div>
      </div>
      <p className="note" style={{ margin: "18px 0 0" }}>{res.tender_screens_note}</p>
    </div>}
  </>);
}

// Bids on a circle; a line for every pair, thick and red when the pair is flagged. Click a line to open that pair.
function Network({ vendors, byPair, sel, onSel }: { vendors: string[]; byPair: Record<string, any>; sel: string; onSel: (p: string) => void }) {
  const n = vendors.length, cx = 210, cy = 175, R = 135;
  const pos: Record<string, [number, number]> = Object.fromEntries(vendors.map((v, i) => {
    const a = -Math.PI / 2 + (2 * Math.PI * i) / n; return [v, [cx + R * Math.cos(a), cy + R * Math.sin(a)]];
  }));
  const pairs = Object.values(byPair) as any[];
  const hotNodes = new Set(pairs.filter((q) => q.flagged).flatMap((q) => q.pair.split("")));
  const rank = (q: any) => (q.pair === sel ? 2 : q.flagged ? 1 : 0);
  const order = [...pairs].sort((a, b) => rank(a) - rank(b));
  return (<svg className="net" viewBox="0 0 420 345" role="img" aria-label={`Pairs of bids. Flagged: ${pairs.filter((q) => q.flagged).map((q) => both(q.pair)).join(", ") || "none"}`}>
    {order.map((q) => { const [a, b] = q.pair.split(""); const [x1, y1] = pos[a]; const [x2, y2] = pos[b];
      return (<g key={q.pair} onClick={() => onSel(q.pair)}>
        <line x1={x1} y1={y1} x2={x2} y2={y2} className={q.pair === sel && q.flagged ? "sel" : q.flagged ? "hot" : q.pair === sel ? "hot" : undefined} />
        <line x1={x1} y1={y1} x2={x2} y2={y2} style={{ stroke: "transparent", strokeWidth: 14 }}><title>{`${both(q.pair)}: ${q.probability.toFixed(2)}`}</title></line>
      </g>); })}
    {pairs.filter((q) => q.flagged || q.pair === sel).map((q) => { const [a, b] = q.pair.split(""); const mx = (pos[a][0] + pos[b][0]) / 2, my = (pos[a][1] + pos[b][1]) / 2;
      return (<g key={`s${q.pair}`} onClick={() => onSel(q.pair)}><rect className="score" x={mx - 19} y={my - 10} width={38} height={20} rx={5} /><text className="score" x={mx} y={my + 4} textAnchor="middle">{q.probability.toFixed(2)}</text></g>); })}
    {vendors.map((v) => { const [x, y] = pos[v]; const isSel = sel.includes(v);
      return (<g key={v} className={isSel && byPair[sel]?.flagged ? "sel" : hotNodes.has(v) ? "hot" : undefined}>
        <circle cx={x} cy={y} r={22} /><text x={x} y={y + 5} textAnchor="middle">{v}</text></g>); })}
  </svg>);
}
