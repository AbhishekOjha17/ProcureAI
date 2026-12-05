"use client";
import Tip from "./Tip";
import { useState } from "react";
import { upload } from "@/lib/api";
import DocUnderstand from "./DocUnderstand";

const HOW: Record<string, string> = { format: "our standard format", table: "the table in the PDF", llm: "the LLM (lines checked against the PDF text)" };

export default function UploadBid({ packageId, projectId, onDone, onClose }: { packageId: string; projectId: string; onDone: () => void; onClose: () => void }) {
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");

  async function send(e: React.FormEvent<HTMLFormElement>, kind: "bid" | "spec") {
    e.preventDefault(); setBusy(true); setErr(""); setMsg("");
    const form = new FormData(e.currentTarget);
    try {
      if (kind === "bid") {
        const r = await upload(`packages/${packageId}/bids`, form);
        setMsg(`Added bid ${r.vendor_short}: ${r.lines} lines read from ${HOW[r.read_by] || r.read_by}, ${r.matched_codes} matched to this package's items.${r.unmatched?.length ? ` Not in this package (kept aside, not compared): ${r.unmatched.join("; ")}.` : ""}`);
      } else {
        const r = await upload(`projects/${projectId}/spec`, form);
        setMsg(`Specification added: ${r.clauses} numbered clauses found.`);
      }
      (e.target as HTMLFormElement).reset(); onDone();
    } catch (x: any) { setErr(x.message); } finally { setBusy(false); }
  }
  return (<div className="card drop" style={{ marginBottom: 14 }}>
    <div className="row between"><h2>Add a document <Tip t="PDF only, up to 8 MB. Each upload goes to the ledger with its sha256 fingerprint." /></h2><button className="btn ghost small" onClick={onClose}>Close</button></div>
    <div className="grid g3">
      <form onSubmit={(e) => send(e, "bid")}>
        <h3>A vendor's bid <Tip t="Any layout: our format, then tables, then the LLM. Only lines that really appear in the PDF are kept." /></h3>
        <input name="vendor_name" placeholder="Vendor name" required style={{ width: "100%", marginBottom: 6 }} />
        <input name="vendor_email" type="email" placeholder="Vendor email (optional)" style={{ width: "100%", marginBottom: 6 }} />
        <input name="file" type="file" accept="application/pdf" required />
        <div style={{ marginTop: 8 }}><button className="btn small" disabled={busy}>{busy ? "Reading…" : "Upload bid"}</button></div>
      </form>
      <form onSubmit={(e) => send(e, "spec")}>
        <h3>The specification <Tip t="A PDF with numbered clauses (3.1, 3.2…). Compliance checks every bid against it." /></h3>
        <input name="file" type="file" accept="application/pdf" required />
        <div style={{ marginTop: 8 }}><button className="btn small" disabled={busy}>{busy ? "Reading…" : "Upload spec"}</button></div>
      </form>
      <DocUnderstand projectId={projectId} />
    </div>
    {msg && <p className="callout info">{msg}</p>}
    {err && <p className="err">{err}</p>}
  </div>);
}
