"use client";
import Link from "next/link";
import { useEffect, useState } from "react";
import { api, inr } from "@/lib/api";

export default function PackageList() {
  const [rows, setRows] = useState<any[] | null>(null);
  const [err, setErr] = useState("");
  useEffect(() => { api("packages").then(setRows).catch((e) => setErr(e.message)); }, []);
  return (<>
    <h1>Packages</h1><p className="sub">Each package is one thing we are buying, with its bids.</p>
    {err && <p className="err">{err}</p>}
    <div className="card"><table><thead><tr><th>Package</th><th>Stage</th><th>Need by</th><th className="num">Estimate</th><th /></tr></thead>
      <tbody>{(rows || []).map((p) => (<tr key={p.id}><td><b>{p.name}</b></td><td>{p.stage}</td><td>{p.need_by}</td><td className="num">{inr(p.estimate_inr)}</td>
        <td className="num"><Link className="btn small" href={`/package/${p.id}`}>Open</Link></td></tr>))}</tbody></table>
      {rows && rows.length === 0 && <p className="note">No packages. Run <span className="mono">python -m seed.load</span> in the api folder.</p>}
    </div></>);
}
