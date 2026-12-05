"use client";
import Tip from "./Tip";
import { inr } from "@/lib/api";
import Label from "./Label";

export default function Leveling({ env }: { env: any }) {
  const res = env.result; const vs = Object.keys(res.vendors);
  return (<div className="card">
    <div className="row between"><h2>Bids levelled line by line <Tip t="Excluded items get a price range from the other bidders, so totals compare like for like. Read from the PDFs without an LLM." /></h2><Label kind={env.meta?.label} /></div>
    <table><thead><tr><th>Totals</th>{vs.map((v) => <th key={v} className="num">Bid {v}</th>)}</tr></thead><tbody>
      <tr><td>Quoted</td>{vs.map((v) => <td key={v} className="num">{inr(res.totals[v].quoted)}</td>)}</tr>
      <tr><td><b>Scope-adjusted</b></td>{vs.map((v) => { const t = res.totals[v].adjusted_range; return <td key={v} className="num"><b>{t[0] === t[1] ? inr(t[0]) : `${inr(t[0])}–${inr(t[1])}`}</b></td>; })}</tr>
      <tr><td>Excluded items</td>{vs.map((v) => <td key={v} className="num">{res.totals[v].excluded_items}</td>)}</tr></tbody></table>
    <h3 style={{ marginTop: 18 }}>All lines</h3>
    <div style={{ maxHeight: 420, overflow: "auto" }}><table><thead><tr><th>Code</th><th>Item</th><th className="num">Qty</th>{vs.map((v) => <th key={v} className="num">{v}</th>)}</tr></thead>
      <tbody>{res.matrix.map((r: any) => (<tr key={r.code}><td className="mono">{r.code}</td><td>{r.description}</td><td className="num">{r.qty}</td>
        {vs.map((v) => { const c = r.prices[v]; return <td key={v} className="num">{c.status === "included" ? inr(c.amount) : <span className="pill flag" title={`${inr(c.range[0])}–${inr(c.range[1])}`}>{c.status}</span>}</td>; })}</tr>))}</tbody></table></div>
  </div>);
}
