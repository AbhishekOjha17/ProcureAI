"use client";
import { useState } from "react";

// Same look as the app: the dark sidebar colour on the left, the grey canvas and a white card on the right.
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
    <div className="login">
      <div className="login-side">
        <img src="/precureai-logo.png" alt="ProcureAI" style={{ height: 40, width: "auto", alignSelf: "flex-start" }} />
        <p className="login-line">Vendors make claims.<br />We check the record.</p>
      </div>
      <div className="login-main">
        <form onSubmit={go} className="card login-card">
          <h1>Sign in</h1>
          <label htmlFor="email" className="login-label">Email</label>
          <input id="email" name="email" type="email" autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} />
          <label htmlFor="password" className="login-label">Password</label>
          <input id="password" name="password" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} placeholder="DEMO_PASSWORD from api/.env" />
          <button className="btn" disabled={busy} style={{ width: "100%", justifyContent: "center", marginTop: 22, padding: "11px 15px" }}>{busy ? "Signing in…" : "Sign in"}</button>
          {err && <p className="err" style={{ marginBottom: 0 }}>{err}</p>}
        </form>
      </div>
      <style>{`
        .login { min-height: 100vh; display: grid; grid-template-columns: minmax(280px, 40%) 1fr; }
        .login-side { background: var(--side); color: #fff; padding: 40px 44px; display: flex; flex-direction: column; justify-content: space-between; }
        .login-line { font-size: 34px; line-height: 1.15; font-weight: 600; letter-spacing: -0.025em; margin: 0 0 24px; }
        .login-main { display: grid; place-items: center; padding: 24px; }
        .login-card { width: 100%; max-width: 380px; padding: 30px 30px 28px; }
        .login-card h1 { margin-bottom: 22px; }
        .login-label { display: block; font-size: 13px; font-weight: 500; margin: 16px 0 6px; }
        @media (max-width: 760px) { .login { grid-template-columns: 1fr; } .login-side { padding: 28px 24px; gap: 28px; } .login-line { font-size: 26px; } }
      `}</style>
    </div>
  );
}
