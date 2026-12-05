import { AGENTS } from "@/lib/agents";
export default function Avatar({ agent, state, size = 24 }: { agent: string; state?: string; size?: number }) {
  return (<span className="av" style={{ background: AGENTS[agent]?.color || "#9aa1ab", width: size, height: size, fontSize: size * 0.45 }} title={agent}>
    {agent[0]?.toUpperCase()}{state && <span className={`st ${state}`} />}</span>);
}
