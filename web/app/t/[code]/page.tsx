"use client";
// The driver's page: open the link, tap one button, and your location is sent every 30 s while the page is open. No login.
import { use, useEffect, useRef, useState } from "react";

export default function DriverPage({ params }: { params: Promise<{ code: string }> }) {
  const { code } = use(params);
  const [info, setInfo] = useState<any>(null);
  const [err, setErr] = useState("");
  const [on, setOn] = useState(false);
  const [last, setLast] = useState<{ at: string; km?: number } | null>(null);
  const pos = useRef<GeolocationPosition | null>(null);
  const watch = useRef<number | null>(null);
  const timer = useRef<any>(null);

  useEffect(() => {
    fetch(`/api/public/t/${code}`).then(async (r) => { const j = await r.json(); if (!r.ok) throw new Error(j.detail || "This link is not valid."); setInfo(j); })
      .catch((e) => setErr(e.message));
    return () => { if (watch.current != null) navigator.geolocation.clearWatch(watch.current); clearInterval(timer.current); };
  }, [code]);

  async function send() {
    const p = pos.current; if (!p) return;
    const r = await fetch(`/api/public/t/${code}/ping`, { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ lat: p.coords.latitude, lon: p.coords.longitude, accuracy: p.coords.accuracy }) }).catch(() => null);
    const j = r ? await r.json().catch(() => ({})) : {};
    if (r?.ok) setLast({ at: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }), km: j.km });
    else setErr("Could not send. We will try again in 30 seconds.");
  }

  function start() {
    setErr("");
    if (!navigator.geolocation) { setErr("This phone browser cannot share location."); return; }
    watch.current = navigator.geolocation.watchPosition((p) => { const first = !pos.current; pos.current = p; if (first) send(); },
      (e) => setErr(e.code === 1 ? "Location permission was refused. Please allow it in your browser settings." : "Could not read your location."),
      { enableHighAccuracy: true, maximumAge: 15000 });
    setOn(true);
    timer.current = setInterval(send, 30000);
  }

  return (<main style={{ minHeight: "100vh", display: "grid", placeItems: "center", padding: 24, background: "var(--bg)" }}>
    <div className="card" style={{ maxWidth: 420, width: "100%", textAlign: "center", padding: "32px 24px" }}>
      <img src="/precureai-logo-light.png" alt="ProcureAI" style={{ height: 28, marginBottom: 20 }} />
      {info ? (<>
        <h1 style={{ fontSize: 22, margin: "0 0 8px" }}>{info.item}</h1>
        <p className="note" style={{ margin: "0 0 24px" }}>Delivery to {info.site}. Share your location so the site team can plan unloading.</p>
        {!on ? <button className="btn" style={{ width: "100%", justifyContent: "center", padding: "14px 18px", fontSize: 16 }} onClick={start}>Share my location</button>
          : <p style={{ fontWeight: 600, margin: 0 }}>{last ? `Sent ✓ at ${last.at}` : "Finding your location…"}</p>}
        {last?.km != null && <p className="note" style={{ marginTop: 6 }}>About {Math.round(last.km)} km from site (straight line).</p>}
        {on && <p className="note" style={{ marginTop: 14 }}>Keep this page open. Your location is sent every 30 seconds.</p>}
      </>) : !err && <p className="note">Loading…</p>}
      {err && <p className="err" style={{ marginTop: 14 }}>{err}</p>}
    </div>
  </main>);
}
