"use client";
// Delivery tracking: where each driver is, how far from our site, and whether the weather there may slow them down.
// Leaflet comes from a CDN at runtime (no npm install). Map tiles: OpenStreetMap.
import { useEffect, useRef, useState } from "react";
import { MapPin, Copy, Check } from "lucide-react";
import { api } from "@/lib/api";
import { ago } from "@/lib/agents";
import Tip from "./Tip";

const LEAFLET = "https://unpkg.com/leaflet@1.9.4/dist/leaflet";
const RISK: Record<string, [string, string]> = {
  high: ["var(--bad)", "var(--bad-soft)"], medium: ["var(--warn)", "var(--warn-soft)"],
  low: ["var(--good)", "var(--good-soft)"], unknown: ["var(--muted)", "#f1f2f4"],
};

function loadLeaflet(): Promise<any> {
  const w = window as any;
  if (w.L) return Promise.resolve(w.L);
  if (w.__leaflet) return w.__leaflet;
  w.__leaflet = new Promise((ok, fail) => {
    const css = document.createElement("link"); css.rel = "stylesheet"; css.href = `${LEAFLET}.css`; document.head.appendChild(css);
    const js = document.createElement("script"); js.src = `${LEAFLET}.js`; js.onload = () => ok(w.L); js.onerror = fail; document.head.appendChild(js);
  });
  return w.__leaflet;
}

function CopyBtn({ text }: { text: string }) {
  const [ok, setOk] = useState(false);
  return (<button className="btn small ghost" onClick={() => { navigator.clipboard?.writeText(text); setOk(true); setTimeout(() => setOk(false), 1500); }}>
    {ok ? <Check size={14} /> : <Copy size={14} />}{ok ? "Copied" : "Copy"}</button>);
}

export default function TrackMap() {
  const [d, setD] = useState<any>(null);
  const [err, setErr] = useState("");
  const [share, setShare] = useState<any>(null);
  const [sel, setSel] = useState<string | null>(null);
  const box = useRef<HTMLDivElement>(null);
  const map = useRef<any>(null);
  const layer = useRef<any>(null);
  const fitted = useRef(false);

  const load = () => api("tracking").then(setD).catch((e) => setErr(e.message));
  useEffect(() => { load(); const t = setInterval(load, 15000); return () => clearInterval(t); }, []);

  // draw / redraw the map when data changes
  useEffect(() => {
    if (!d || !box.current) return;
    let gone = false;
    loadLeaflet().then((L) => {
      if (gone || !box.current) return;
      if (!map.current) {
        map.current = L.map(box.current, { scrollWheelZoom: false }).setView([d.site.lat, d.site.lon], 6);
        L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 18, attribution: "© OpenStreetMap contributors" }).addTo(map.current);
      }
      layer.current?.remove();
      const g = L.layerGroup().addTo(map.current);
      layer.current = g;
      const dot = (color: string, size: number) => L.divIcon({ className: "", iconSize: [size, size], iconAnchor: [size / 2, size / 2],
        html: `<div style="width:${size}px;height:${size}px;border-radius:50%;background:${color};border:3px solid #fff;box-shadow:0 1px 4px rgba(0,0,0,.35)"></div>` });
      L.marker([d.site.lat, d.site.lon], { icon: dot("var(--ink)", 18) }).addTo(g).bindPopup(`<b>${d.site.name}</b><br>Final delivery point`);
      const pts: any[] = [[d.site.lat, d.site.lon]];
      for (const o of d.orders) {
        if (!o.latest) continue;
        const c = RISK[o.weather?.level || "unknown"][0];          // CSS variables work inside Leaflet's HTML icons
        if (o.trail.length > 1) L.polyline(o.trail, { color: "#111216", weight: 3, opacity: 0.7 }).addTo(g);
        L.polyline([[o.latest.lat, o.latest.lon], [d.site.lat, d.site.lon]], { color: "#9aa1ab", weight: 2, dashArray: "6 6" }).addTo(g);
        const m = L.marker([o.latest.lat, o.latest.lon], { icon: dot(c, sel === o.po_id ? 20 : 15) }).addTo(g)
          .bindPopup(`<b>${o.item}</b><br>${o.vendor}<br>${o.distance.km} km from ${d.site.name} (straight line)<br>`
            + `ETA ~${o.distance.eta_hours} h at an assumed ${d.assumed_kmh} km/h<br>Weather: ${o.weather?.level || "unknown"}`);
        if (sel === o.po_id) m.openPopup();
        pts.push([o.latest.lat, o.latest.lon]);
      }
      if (pts.length > 1 && !sel && !fitted.current) { map.current.fitBounds(pts, { padding: [40, 40], maxZoom: 9 }); fitted.current = true; }
    }).catch(() => setErr("Could not load the map library (check your internet connection)."));
    return () => { gone = true; };
  }, [d, sel]);

  useEffect(() => {
    const o = d?.orders?.find((x: any) => x.po_id === sel);
    if (o?.latest && map.current) map.current.setView([o.latest.lat, o.latest.lon], 9);
  }, [sel]);  // eslint-disable-line react-hooks/exhaustive-deps

  async function ask(po: string) {
    setErr("");
    try { setShare(await api(`tracking/${po}/link`, { method: "POST" })); } catch (e: any) { setErr(e.message); }
  }

  const tracked = (d?.orders || []).filter((o: any) => o.latest).length;
  return (<>
    <div style={{ marginBottom: 24 }}><h1>Tracking</h1>
      <div className="sub" style={{ margin: 0 }}>Where each delivery is, how far from {d?.site?.name || "site"}, and whether the weather may slow it down.</div></div>
    {err && <p className="err">{err}</p>}
    <div style={{ display: "grid", gridTemplateColumns: "minmax(0, 1.5fr) minmax(0, 1fr)", gap: 14, alignItems: "start" }}>
      <div className="card" style={{ padding: 10 }}>
        <div ref={box} style={{ height: 520, borderRadius: 12, overflow: "hidden", background: "#e6e8ec" }} />
        <p className="note" style={{ margin: "10px 6px 2px" }}>
          Black dot = {d?.site?.name || "site"}. Coloured dots = drivers, coloured by weather risk. Dashed line = straight line to site.</p>
      </div>
      <div className="card">
        <div className="row between"><h2 style={{ margin: 0 }}>Deliveries <Tip t={`Distance is a straight line. ETA uses road distance ≈ 1.3 × straight line at an assumed ${d?.assumed_kmh || 45} km/h. Weather: Open-Meteo, next 24 h, labelled rule (thunderstorm, rain over 10 mm/h or gusts over 60 km/h = high).`} /></h2>
          <span className="note">{tracked} of {d?.orders?.length || 0} sharing</span></div>
        {!d && !err && <p className="note">Loading…</p>}
        {(d?.orders || []).map((o: any) => { const r = RISK[o.weather?.level || "unknown"]; return (
          <div key={o.po_id} onClick={() => o.latest && setSel(sel === o.po_id ? null : o.po_id)}
            style={{ padding: "14px 10px", borderTop: "1px solid var(--line)", borderRadius: 10, cursor: o.latest ? "pointer" : undefined,
              background: sel === o.po_id ? "#f7f8fa" : undefined }}>
            <div className="row between" style={{ gap: 8 }}>
              <b style={{ fontWeight: 600 }}>{o.item}</b>
              {o.weather && <span className="pill" style={{ background: r[1], color: r[0], fontWeight: 600 }}>Weather {o.weather.level}</span>}
            </div>
            <div className="note" style={{ marginTop: 2 }}>{o.vendor}. Needed {o.need_by}</div>
            {o.latest ? (<>
              <div className="row" style={{ gap: 18, marginTop: 8 }}>
                <span><span className="fig" style={{ fontSize: 20, fontWeight: 600 }}>{Math.round(o.distance.km)}</span> <span className="note">km away</span></span>
                <span><span className="fig" style={{ fontSize: 20, fontWeight: 600 }}>~{o.distance.eta_hours}</span> <span className="note">h (assumed)</span></span>
              </div>
              <div className="note" style={{ marginTop: 4 }}>Last seen {ago(o.latest.at)} via {o.latest.source === "web" ? "web link" : o.latest.source === "telegram_live" ? "Telegram live location" : "Telegram"}
                {o.weather?.reasons?.length ? `. ${o.weather.reasons.join("; ")}` : ""}</div>
            </>) : <div className="note" style={{ marginTop: 8 }}>{o.link ? "Link sent, waiting for the driver." : "No location yet."}</div>}
            <button className="btn small ghost" style={{ marginTop: 10 }} onClick={(e) => { e.stopPropagation(); ask(o.po_id); }}>
              <MapPin size={14} />Ask driver for location</button>
            {share?.po_id === o.po_id && (<div style={{ marginTop: 10, padding: 12, background: "#f7f8fa", borderRadius: 10 }} onClick={(e) => e.stopPropagation()}>
              <div className="note" style={{ marginBottom: 6 }}>Send this to the driver (WhatsApp, SMS or Telegram):</div>
              <p style={{ margin: "0 0 8px", fontSize: 13 }}>{share.message}</p>
              <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
                <CopyBtn text={share.message} />
                {share.telegram_link && <a className="btn small ghost" href={share.telegram_link} target="_blank" rel="noreferrer">Telegram link</a>}
                <a className="btn small ghost" href={share.web_link} target="_blank" rel="noreferrer">Web link</a>
              </div>
            </div>)}
          </div>); })}
      </div>
    </div>
  </>);
}
