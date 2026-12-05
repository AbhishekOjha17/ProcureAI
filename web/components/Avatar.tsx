"use client";
// Agent picture: uses web/public/agents/<name>.png when it exists, the agent's initial on its colour until then.
import { useState } from "react";
import { AGENTS } from "@/lib/agents";
export default function Avatar({ agent, state, size = 24 }: { agent: string; state?: string; size?: number }) {
  const [img, setImg] = useState(true);
  const known = !!AGENTS[agent];
  return (<span className="av" style={{ background: img && known ? "transparent" : AGENTS[agent]?.color || "#9aa1ab", width: size, height: size, fontSize: size * 0.45 }} title={agent}>
    {img && known ? <img src={`/agents/${agent}.png`} alt="" width={size} height={size} onError={() => setImg(false)} /> : agent[0]?.toUpperCase()}
    {state && <span className={`st ${state}`} />}</span>);
}
