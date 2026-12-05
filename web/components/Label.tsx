// Every number carries where it comes from: measured, simulated, synthetic, target or demo.
export default function Label({ kind }: { kind?: string }) {
  const k = (kind || "demo").toLowerCase();
  const text: Record<string, string> = { measured: "measured", simulated: "simulated", synthetic: "synthetic data", target: "target", demo: "demo data", stub: "stub", sourced: "from the web" };
  return <span className={`pill ${k}`} title={k === "synthetic" ? "Trained and tested on data we generated" : k === "simulated" ? "Result inside our simulator" : k === "sourced" ? "Taken from public web pages; every line links to its page" : undefined}>{text[k] || k}</span>;
}
