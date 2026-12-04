"use client";
import Link from "next/link";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";

export default function JobList() {
  const [jobs, setJobs] = useState<any[]>([]);
  useEffect(() => { api("jobs?limit=30").then(setJobs).catch(() => {}); }, []);
  return (<>
    <h1>Agent anatomy</h1><p className="sub">Pick a run to see which agent did what, when, and why.</p>
    <div className="card"><table><thead><tr><th>Run</th><th>Template</th><th>Status</th><th>Started by</th><th>When</th></tr></thead>
      <tbody>{jobs.map((j) => (<tr key={j.id}><td><Link href={`/anatomy/${j.id}`}>{j.goal}</Link></td><td className="mono">{j.template}</td>
        <td>{j.status}</td><td>{j.principal?.name || j.principal?.kind}</td><td className="note">{new Date(j.created_at).toLocaleString()}</td></tr>))}</tbody></table>
      {jobs.length === 0 && <p className="note">No runs yet. Open a package and click Run checks.</p>}</div></>);
}
