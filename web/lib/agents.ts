// One colour and one line per agent, used everywhere (sidebar, board, feed, charts).
export const AGENTS: Record<string, { color: string; does: string }> = {
  conductor: { color: "#7c5cff", does: "Plans jobs, recovers after restarts" },
  auditor: { color: "#2f6fed", does: "Checks bids and specs" },
  tracker: { color: "#f08c2e", does: "Watches orders after award" },
  scout: { color: "#12a594", does: "Finds vendors before bids" },
  herald: { color: "#e5484d", does: "Tells the right person" },
  receiver: { color: "#8e8e93", does: "Checks deliveries on arrival" },
};
const OWNER: Record<string, string> = { records: "auditor", docs: "scout" };
export const agentOf = (s?: string | null) => { const a = (s || "").replace(/^agent:/, "").split(".")[0]; return OWNER[a] || a; };
export const colorOf = (a?: string | null) => AGENTS[agentOf(a)]?.color || "#9aa1ab";
export function ago(iso?: string | null) {
  if (!iso) return "never";
  const s = Math.round((Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 0) { const f = -s; return f < 60 ? `in ${f}s` : f < 3600 ? `in ${Math.round(f / 60)}m` : `in ${Math.round(f / 3600)}h`; }
  return s < 60 ? `${s}s ago` : s < 3600 ? `${Math.round(s / 60)}m ago` : s < 86400 ? `${Math.round(s / 3600)}h ago` : `${Math.round(s / 86400)}d ago`;
}
export const inr = (n?: number | null) => n == null ? "—" : n >= 1e7 ? `₹${(n / 1e7).toFixed(2)} Cr` : n >= 1e5 ? `₹${(n / 1e5).toFixed(1)} L` : `₹${Math.round(n).toLocaleString("en-IN")}`;
