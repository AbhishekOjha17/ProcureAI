"use client";
// MCP: every agent is also an MCP server. This page shows the servers and their tools, makes API keys (admins),
// and gives copy-paste setup for Claude, Cursor, ChatGPT and code. A last section lists outside MCP servers our agents could use next.
import { useEffect, useState } from "react";
import { ArrowRight, Check, Copy, KeyRound, ShieldCheck } from "lucide-react";
import { api } from "@/lib/api";
import { AGENTS } from "@/lib/agents";
import Avatar from "./Avatar";
import Tip from "./Tip";

const CLIENTS = ["Claude Code", "Claude Desktop", "Cursor", "ChatGPT", "Python", "OpenAI Agents SDK"] as const;
type Client = (typeof CLIENTS)[number];

function CopyBtn({ text, label = "Copy" }: { text: string; label?: string }) {
  const [ok, setOk] = useState(false);
  return (<button type="button" className="btn ghost small" onClick={async () => { try { await navigator.clipboard.writeText(text); setOk(true); setTimeout(() => setOk(false), 1500); } catch {} }}>
    {ok ? <Check size={13} /> : <Copy size={13} />}{ok ? "Copied" : label}</button>);
}

export default function McpPage() {
  const [info, setInfo] = useState<any>(null);
  const [err, setErr] = useState("");
  const [keys, setKeys] = useState<any[]>([]);
  const [name, setName] = useState("Claude Desktop on my laptop");
  const [fresh, setFresh] = useState<any>(null);
  const [client, setClient] = useState<Client>("Claude Code");
  const [agent, setAgent] = useState("auditor");
  const loadKeys = () => api("api-keys").then(setKeys).catch(() => {});
  useEffect(() => { api("mcp/info").then((x) => { setInfo(x); if (x.is_admin) loadKeys(); }).catch((e) => setErr(e.message)); }, []);
  async function makeKey() {
    try { setFresh(await api("api-keys", { json: { name } })); loadKeys(); } catch (e: any) { setErr(e.message); }
  }
  async function revoke(id: string) { try { await api(`api-keys/${id}/revoke`, { method: "POST" }); loadKeys(); } catch (e: any) { setErr(e.message); } }

  if (!info) return <p className="note">{err || "Loading…"}</p>;
  const srv = info.servers.find((s: any) => s.agent === agent) || info.servers[0];
  const url = srv.url, key = fresh?.key || "cc_live_your_key", tool = srv.tools.find((t: any) => t.status === "real")?.name || srv.tools[0]?.name || "tool_name";
  const local = /localhost|127\.0\.0\.1/.test(url);
  const snippet: Record<Client, { file?: string; code: string; steps?: string[] }> = {
    "Claude Code": { code: `claude mcp add --transport http countercheck-${agent} ${url} \\\n  --header "x-api-key: ${key}"` },
    "Claude Desktop": { file: "claude_desktop_config.json", code: JSON.stringify({ mcpServers: { [`countercheck-${agent}`]: {
      command: "npx", args: ["-y", "mcp-remote", url, "--header", "x-api-key:${CC_KEY}"], env: { CC_KEY: key } } } }, null, 2) },
    Cursor: { file: "~/.cursor/mcp.json", code: JSON.stringify({ mcpServers: { [`countercheck-${agent}`]: { url, headers: { "x-api-key": "${env:CC_KEY}" } } } }, null, 2) },
    ChatGPT: { code: `${url}?key=${key}`, steps: [
      "ChatGPT needs a public HTTPS address, so use the deployed backend (Render) or a tunnel, not localhost.",
      "Settings, Apps (or Connectors), Advanced settings: turn on Developer mode.",
      "Create a custom app. Paste the address above, with your key at the end.",
      "Authentication: No authentication. The key in the address does the checking.",
      "Use a separate key for ChatGPT so you can revoke it on its own. Developer mode plans vary; check OpenAI's help page."] },
    Python: { file: "pip install mcp", code: `import asyncio
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

async def main():
    async with streamablehttp_client("${url}", headers={"x-api-key": "${key}"}) as (read, write, _):
        async with ClientSession(read, write) as s:
            await s.initialize()
            print([t.name for t in (await s.list_tools()).tools])
            print(await s.call_tool("${tool}", {}))

asyncio.run(main())` },
    "OpenAI Agents SDK": { file: "pip install openai-agents", code: `import asyncio
from agents import Agent, Runner
from agents.mcp import MCPServerStreamableHttp

async def main():
    async with MCPServerStreamableHttp(params={"url": "${url}", "headers": {"x-api-key": "${key}"}}) as cc:
        buyer = Agent(name="Buyer", instructions="Use the Countercheck tools. Never send anything yourself.", mcp_servers=[cc])
        print((await Runner.run(buyer, "Check the LT switchgear bids for cover bids")).final_output)

asyncio.run(main())` },
  };
  const s = snippet[client];
  const total = info.servers.reduce((a: number, x: any) => a + x.tools.length, 0);

  return (<>
    <div style={{ marginBottom: 24 }}><h1>MCP</h1><div className="sub" style={{ margin: 0 }}>Use our agents from Claude, ChatGPT, Cursor or your own code.</div></div>

    <div className="card dark mb" style={{ padding: "26px 28px" }}>
      <div className="mcp-flow">
        <div className="mcp-box"><span className="note">Any MCP client</span><b>Claude, ChatGPT, Cursor, your code</b></div>
        <div className="mcp-link"><span>HTTPS + x-api-key</span><ArrowRight size={16} /></div>
        <div className="mcp-box"><span className="note">{info.servers.length} servers, {total} tools</span><b>One server per agent</b></div>
        <div className="mcp-link"><span>same checks as the app</span><ArrowRight size={16} /></div>
        <div className="mcp-box"><span className="note">Role, daily quota, ledger</span><b>Nothing is sent without a person</b></div>
      </div>
    </div>

    <h2 style={{ marginBottom: 12 }}>Servers and tools</h2>
    <div className="grid g3 mb" style={{ alignItems: "start" }}>
      {info.servers.map((x: any) => (<div key={x.agent} className="card" style={agent === x.agent ? { boxShadow: "inset 0 0 0 1.5px var(--ink), var(--shadow)" } : undefined}>
        <div className="row between" style={{ flexWrap: "nowrap" }}><span className="row" style={{ gap: 10, flexWrap: "nowrap" }}><Avatar agent={x.agent} size={30} />
          <span><b style={{ textTransform: "capitalize", fontSize: 15 }}>{x.agent}</b><div className="note" style={{ fontSize: 12.5 }}>{AGENTS[x.agent]?.does}</div></span></span>
          <button type="button" className={`btn small ${agent === x.agent ? "" : "ghost"}`} onClick={() => setAgent(x.agent)}>{agent === x.agent ? "Selected" : "Use"}</button></div>
        <div className="row" style={{ margin: "14px 0 10px", gap: 8, flexWrap: "nowrap" }}><code className="mono" style={{ flex: 1, minWidth: 0, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", background: "#f6f7f9", padding: "6px 8px", borderRadius: 8 }}>{x.url}</code><CopyBtn text={x.url} label="URL" /></div>
        {x.tools.length === 0 ? <p className="note" style={{ margin: 0 }}>No tools yet (round 2).</p> :
          x.tools.map((t: any) => (<div key={t.name} style={{ padding: "8px 0", borderTop: "1px solid var(--line)" }}>
            <div className="row between" style={{ flexWrap: "nowrap" }}><span className="mono" style={{ fontWeight: 500, color: "var(--ink)" }}>{t.name}</span>
              {t.status !== "real" && <span className="pill demo">placeholder</span>}</div>
            <div className="note" title={t.description} style={{ fontSize: 12.5, marginTop: 2, display: "-webkit-box", WebkitLineClamp: 2, WebkitBoxOrient: "vertical", overflow: "hidden" }}>{t.description}</div></div>))}
      </div>))}
    </div>

    <div className="grid g-11 mb" style={{ alignItems: "start" }}>
      <div className="card">
        <h2><span className="row" style={{ gap: 8 }}><KeyRound size={16} />API keys</span></h2>
        {!info.is_admin ? <p className="note">Ask an admin to make a key for you. Each key has the "Outside agent (MCP)" role and 500 calls a day.</p> : (<>
          <div className="row" style={{ flexWrap: "nowrap" }}><input value={name} onChange={(e) => setName(e.target.value)} aria-label="Key name" />
            <button className="btn" type="button" onClick={makeKey} disabled={!name.trim()}>Make a key</button></div>
          {fresh && (<div className="callout warn" style={{ marginTop: 14 }}>
            <div className="row between" style={{ flexWrap: "nowrap" }}><code className="mono" style={{ fontSize: 13.5, overflowWrap: "anywhere" }}>{fresh.key}</code><CopyBtn text={fresh.key} /></div>
            <div className="note" style={{ marginTop: 6 }}>Shown once. It is already filled into the setup on the right.</div></div>)}
          {keys.length > 0 && <table style={{ marginTop: 16 }}><thead><tr><th>Name</th><th>Starts with</th><th className="num">Today</th><th /></tr></thead>
            <tbody>{keys.map((k) => (<tr key={k.id} style={k.revoked ? { opacity: 0.5 } : undefined}><td>{k.name}</td><td className="mono">{k.key_prefix}…</td>
              <td className="num">{k.calls_today} / {k.daily_quota}</td>
              <td style={{ textAlign: "right" }}>{k.revoked ? <span className="note">revoked</span> : <button type="button" className="btn ghost small" onClick={() => revoke(k.id)}>Revoke</button>}</td></tr>))}</tbody></table>}
        </>)}
        <p className="note" style={{ margin: "16px 0 0" }}><ShieldCheck size={13} style={{ verticalAlign: -2, marginRight: 4 }} />Every call is checked against the key's role, counted against its quota and written to the ledger.</p>
      </div>

      <div className="card">
        <div className="row between" style={{ marginBottom: 12 }}><h2 style={{ margin: 0 }}>Connect <span style={{ textTransform: "capitalize" }}>{agent}</span></h2>
          {local && <span className="pill target">Local address <Tip t="Claude Code, Claude Desktop, Cursor and code on this computer can use it. ChatGPT needs the deployed HTTPS address." /></span>}</div>
        <div className="tabs" style={{ margin: "0 0 14px" }}>{CLIENTS.map((c) => <button key={c} type="button" className={client === c ? "on" : ""} onClick={() => setClient(c)}>{c}</button>)}</div>
        {s.file && <div className="note mono" style={{ marginBottom: 6 }}>{s.file}</div>}
        <div style={{ position: "relative" }}><pre className="code" style={{ margin: 0, whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{s.code}</pre>
          <div style={{ position: "absolute", top: 8, right: 8 }}><CopyBtn text={s.code} /></div></div>
        {s.steps && <ol style={{ margin: "14px 0 0", paddingLeft: 18, display: "grid", gap: 6, fontSize: 13.5 }}>{s.steps.map((x) => <li key={x}>{x}</li>)}</ol>}
      </div>
    </div>

    <h2 style={{ marginBottom: 6 }}>Outside MCP servers our agents could use next</h2>
    <p className="note" style={{ margin: "0 0 14px" }}>The other direction: our agents as MCP clients. Not connected yet; each would get its own access level on the Access page.</p>
    <div className="grid g3">
      {[["Herald", "herald", "Slack or Microsoft Teams", "Post approvals and late-order alerts in the project channel, with Approve buttons."],
        ["Scout", "scout", "Google Drive or SharePoint", "Read new specs and drawings the moment they land in the project folder."],
        ["Auditor", "auditor", "GST and company registry lookups", "Check a bidder's GSTIN and directors before award; feeds Cartel Lens."],
        ["Tracker", "tracker", "Shipment tracking", "Follow the truck or e-way bill instead of waiting for the vendor's reply."],
        ["Conductor", "conductor", "Read-only Postgres", "Let Ask the data query the live tables directly, never write."],
        ["Receiver", "receiver", "Camera or phone photos", "Match a delivery photo's nameplate against the order."]].map(([who, a, what, why]) => (
        <div key={what} className="card" style={{ display: "grid", gap: 8, alignContent: "start" }}>
          <span className="row" style={{ gap: 8 }}><Avatar agent={a} size={22} /><span className="note" style={{ fontWeight: 500 }}>{who}</span></span>
          <b style={{ fontWeight: 600 }}>{what}</b><span className="note">{why}</span></div>))}
    </div>

    <style>{`
      .mcp-flow { display: grid; grid-template-columns: 1fr auto 1fr auto 1fr; align-items: center; gap: 14px; }
      .mcp-box { border: 1px solid var(--dark-line); border-radius: 12px; padding: 14px 16px; display: grid; gap: 4px; background: var(--dark-2); }
      .mcp-box b { font-weight: 600; font-size: 15px; }
      .mcp-link { display: grid; justify-items: center; gap: 4px; color: var(--dark-muted); font-size: 12px; text-align: center; }
      @media (max-width: 900px) { .mcp-flow { grid-template-columns: 1fr; } .mcp-link svg { transform: rotate(90deg); } }
    `}</style>
  </>);
}
