// Was this message really emailed? sent = via Gmail; blocked = address not on the allow-list;
// failed = Gmail refused (hover for why); simulated = Gmail not set up when it was sent.
export default function Delivery({ d, to, note }: { d?: string | null; to?: string | null; note?: string | null }) {
  if (!d) return null;
  const text: Record<string, string> = { sent: `emailed${to ? " to " + to : ""}`, blocked: `blocked: ${to || "address"} not on allow-list`,
    failed: "Gmail refused it", simulated: "simulated (Gmail was off)" };
  const cls = d === "simulated" ? "simulated-mail" : d === "failed" ? "blocked" : d;
  return (<span style={{ marginLeft: 6 }}><span className={`pill ${cls}`} title={note || to || undefined}>{text[d] || d}</span>
    {note && d !== "sent" && <span className="note" style={{ marginLeft: 6 }}>{note}</span>}</span>);
}
