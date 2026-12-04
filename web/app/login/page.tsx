"use client";
import { useState } from "react";

const DEMO = [["buyer@countercheck.demo", "Procurement manager (can approve)"], ["engineer@countercheck.demo", "Project engineer"],
              ["site@countercheck.demo", "Site supervisor (no prices)"], ["admin@countercheck.demo", "Admin"]];

export default function Login() {
  const [email, setEmail] = useState("buyer@countercheck.demo");
  const [password, setPassword] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  async function go(e: React.FormEvent) {
    e.preventDefault(); setBusy(true); setErr("");
    const r = await fetch("/api/auth/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ email, password }) });
    const d = await r.json().catch(() => ({}));
    setBusy(false);
    if (!r.ok) return setErr(d.detail || "Login failed");
    window.location.href = "/today";
  }
  return (
    <div style={{ minHeight: "100vh", display: "grid", placeItems: "center", padding: 20 }}>
      <form onSubmit={go} className="card" style={{ width: 380 }}>
        <h1>Countercheck</h1>
        <p className="sub">Vendors make claims. We check the record.</p>
        <label className="note">Email</label>
        <select value={email} onChange={(e) => setEmail(e.target.value)} style={{ margin: "4px 0 12px" }}>
          {DEMO.map(([e, r]) => <option key={e} value={e}>{e} · {r}</option>)}
        </select>
        <label className="note">Password</label>
        <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} placeholder="DEMO_PASSWORD from api/.env" style={{ margin: "4px 0 14px" }} />
        <button className="btn" disabled={busy} style={{ width: "100%" }}>{busy ? "Signing in…" : "Sign in"}</button>
        {err && <p className="err">{err}</p>}
        <p className="note" style={{ marginTop: 14 }}>All data in this demo is synthetic and labelled as such.</p>
      </form>
    </div>
  );
}
