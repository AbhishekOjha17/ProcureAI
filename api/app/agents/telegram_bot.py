"""Telegram front door: link a chat to a user, then talk to the agents in plain words.

Everything runs as the linked person (same role, same data scopes) and approvals go through the same
`decide_approval` function the web app uses, so the checks are identical.
"""
from __future__ import annotations

import asyncio
import difflib
import html
import logging
import re
import uuid

import asyncpg

from app.harness.core import Forbidden, Principal
from app.integrations import telegram as tg
from app.integrations import voice as stt

log = logging.getLogger("telegram.bot")

LINK_FIRST = "Link this chat first: in Countercheck open Connect → Telegram and send /start CODE"
HELP = ("<b>What I can do</b> (or just say it in plain words, or send a voice note)\n"
        "/today - approvals waiting for you\n"
        "/orders - open orders and delays\n"
        "/agents - what the agents are doing\n"
        "/check - audit the bids   /watch - chase late orders\n"
        "/ask question - chart or table from the data\n"
        "/forecast - when will orders arrive\n"
        "/cartel - cover-bid check   /spec - spec gaps\n"
        "/chase item - follow-up draft for one order\n"
        "/run agent task - wake an agent (managers)\n"
        "/pdf - leveling summary as PDF\n"
        "/locate item - link to send a delivery driver so they share their location\n"
        "Reply to an approval card to change the draft.")
UNKNOWN = ("I didn't get that. Try:\n- what is waiting for me\n- chart of total price by vendor\n- when will the busduct arrive")
INTENTS = {"today", "orders", "agents", "check", "watch", "help", "ask", "forecast", "cartel", "spec", "run", "chase", "pdf", "locate"}
E = html.escape
WAIT_SECONDS = 120
POLL_S = 1.0
_tasks: set = set()                    # background jobs (kept so they are not garbage collected)
MANAGER_ROLES = {"procurement manager", "admin"}


def _spawn(coro) -> None:
    t = asyncio.ensure_future(coro)
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)


# ---------------------------------------------------------------- entry point
async def handle_update(conn, update: dict) -> None:
    """One Telegram update: a message (text, reply or voice note) or a button tap. Never raises for user errors."""
    if update.get("callback_query"):
        await _on_callback(conn, update["callback_query"])
        return
    msg = update.get("message") or update.get("edited_message")
    if not msg:
        return
    chat_id = msg["chat"]["id"]
    if msg.get("location"):                        # a delivery driver sharing (live) location
        await _driver_location(conn, chat_id, msg, live=bool(update.get("edited_message")) or bool(msg["location"].get("live_period")))
        return
    if update.get("edited_message"):
        return
    text = (msg.get("text") or "").strip()
    voice = msg.get("voice") or msg.get("audio")
    if not text and not voice:
        return
    if text and text.split()[0].split("@")[0].lower() == "/start":
        parts = text.split()
        if len(parts) > 1 and parts[1].lower().startswith("trk_"):
            await _driver_start(conn, chat_id, parts[1][4:], msg.get("from") or {})
            return
        await _link(conn, chat_id, parts[1] if len(parts) > 1 else "", (msg.get("from") or {}).get("username"))
        return
    user = await _linked_user(conn, chat_id)
    if user is None:
        await tg.send(chat_id, E(LINK_FIRST), agent="herald")
        return
    if text and text.split()[0].split("@")[0].lower() == "/stop":
        await conn.execute("DELETE FROM telegram_links WHERE chat_id=$1", chat_id)
        await tg.send(chat_id, "<b>Unlinked.</b>\nSend /start CODE to link again.", agent="herald")
        return
    p = Principal("user", str(user["id"]), str(user["role_id"]), user["name"])
    if not text:                                   # voice note: turn it into text, then treat it like typed text
        text = await _hear(conn, chat_id, voice)
        if not text:
            return
    try:
        await _handle_text(conn, chat_id, user, p, text, msg.get("reply_to_message"))
    except (PermissionError, Forbidden, ValueError):
        await tg.send(chat_id, "Your role can't start that.", agent="conductor")


async def _hear(conn, chat_id: int, voice: dict) -> str:
    audio = await tg.download_file(voice.get("file_id") or "")
    if not audio:
        await tg.send(chat_id, "I couldn't download that voice note. Please try again.", agent="receiver")
        return ""
    res = await stt.transcribe(audio, voice.get("mime_type") or "audio/ogg")
    if not res.get("text"):
        why = "No speech service is set up yet." if not res.get("provider") else "I couldn't make out any words."
        await tg.send(chat_id, f"I can't read voice notes right now. {why} Please type it.", agent="receiver")
        return ""
    await tg.send(chat_id, "🎙 heard: " + E(res["text"]), agent="receiver")
    return res["text"]


async def _handle_text(conn, chat_id: int, user, p: Principal, text: str, reply_to: dict | None) -> None:
    if reply_to and reply_to.get("message_id"):
        row = await conn.fetchrow("SELECT kind, ref FROM telegram_messages WHERE chat_id=$1 AND message_id=$2",
                                  chat_id, int(reply_to["message_id"]))
        if row is not None and not text.startswith("/"):
            await _on_reply(conn, chat_id, user, p, text, row)
            return
    intent = await _intent(conn, text)
    arg = text.split(None, 1)[1].strip() if text.startswith("/") and len(text.split(None, 1)) > 1 else (
        "" if text.startswith("/") else text)
    handlers = {"today": _today, "orders": _orders, "agents": _agents, "check": _check, "watch": _watch, "ask": _ask_cmd,
                "forecast": _forecast, "cartel": _cartel, "spec": _spec, "run": _run, "chase": _chase, "pdf": _pdf,
                "locate": _locate}
    if intent == "unknown":
        await tg.send(chat_id, UNKNOWN, agent="conductor")
        return
    await handlers.get(intent, _help)(conn, chat_id, p, arg)


# ---------------------------------------------------------------- linking and identity
async def _linked_user(conn, chat_id: int):
    return await conn.fetchrow("SELECT u.id, u.name, u.role_id FROM telegram_links l JOIN users u ON u.id=l.user_id "
                               "WHERE l.chat_id=$1", chat_id)


async def _link(conn, chat_id: int, code: str, username: str | None) -> None:
    code = code.strip().upper()
    row = await conn.fetchrow("SELECT user_id FROM telegram_link_codes WHERE code=$1 AND expires_at > now()", code) if code else None
    if row is None:
        await tg.send(chat_id, E("That code is wrong or expired. Get a new one in Countercheck: Connect → Telegram."), agent="herald")
        return
    async with conn.transaction():
        await conn.execute("DELETE FROM telegram_link_codes WHERE code=$1", code)
        await conn.execute("INSERT INTO telegram_links (chat_id, user_id, username) VALUES ($1,$2,$3) "
                           "ON CONFLICT (chat_id) DO UPDATE SET user_id=EXCLUDED.user_id, username=EXCLUDED.username, linked_at=now()",
                           chat_id, row["user_id"], username)
    u = await conn.fetchrow("SELECT u.name, r.name role FROM users u JOIN roles r ON r.id=u.role_id WHERE u.id=$1", row["user_id"])
    await tg.send(chat_id, f"<b>Linked as {E(u['name'])} ({E(u['role'])})</b>\nTry /today, /orders or /help.", agent="herald")


async def _hides_money(conn, p: Principal) -> bool:
    v = await conn.fetchval("SELECT value FROM role_data_scopes WHERE role_id=$1 AND scope='vendor_prices'", uuid.UUID(p.role_id))
    return v == "hidden"


# ---------------------------------------------------------------- intent
async def _intent(conn, text: str) -> str:
    cmd = text.split()[0].lower().split("@")[0]
    if cmd.startswith("/"):
        return cmd[1:] if cmd[1:] in INTENTS else "help"
    word = ""
    try:
        from app.llm import router
        res = await router.complete(task="telegram_intent", conn=conn, skill_id="telegram.intent", fallback="help", max_tokens=20,
                                   messages=[{"role": "system", "content": "Reply with ONE word from: today, orders, agents, check, watch, ask, forecast, cartel, spec, run, chase, pdf, locate, help. "
                                              "today=pending approvals, orders=deliveries, agents=agent status, check=audit bids, watch=chase all late orders, "
                                              "ask=a question or chart about data, forecast=when will orders arrive, cartel=cover-bid/collusion check, "
                                              "spec=spec compliance gaps, run=wake an agent, chase=follow up one named order, pdf=leveling summary PDF, locate=find or ask where a delivery driver/truck is."},
                                             {"role": "user", "content": text[:300]}])
        m = re.search(r"[a-z]+", str(res.get("text", "")).lower())
        word = m.group(0) if m else ""
    except Exception as e:
        log.warning("intent llm failed: %s", type(e).__name__)
    return word if word in INTENTS - {"help"} else _keywords(text)


AGENT_WORDS = {"tracker": "tracker", "track": "tracker", "auditor": "auditor", "audit": "auditor", "scout": "scout",
               "herald": "herald"}


def _keywords(text: str) -> str:
    t = text.lower()
    has = lambda *ws: any(w in t for w in ws)
    if has("help", "what can you do"):
        return "help"
    if has("pdf", "download"):
        return "pdf"
    if has("cartel", "cover bid", "cover-bid", "collusion", "rigged"):
        return "cartel"
    if has("compliance", "spec gap", "specification", "spec "):
        return "spec"
    if has("when will", "arrive", "lead time", "forecast", "eta"):
        return "forecast"
    if re.search(r"\b(wake|run|start)\b", t) and re.search(r"\b(tracker|auditor|scout|herald|audit|track)\b", t):
        return "run"
    if has("locate", "location", "where is the driver", "where is the truck", "track the"):
        return "locate"
    if has("chase", "follow up", "follow-up"):
        return "chase"
    if has("watch"):
        return "watch"
    if has("wait", "pending", "approv", "today", "todo"):
        return "today"
    if has("chart", "plot", "graph", "show me", "which vendor", "cheapest", "lowest", "highest", "how many", "compare", "average", "breakdown"):
        return "ask"
    if has("agent", "status", "who is working", "working"):
        return "agents"
    if has("bid", "audit"):
        return "check"
    if has("order", "deliver", "late", "slip"):
        return "orders"
    if has("check"):
        return "check"
    return "unknown"


def _guess_dataset(text: str) -> str:
    t = text.lower()
    if any(w in t for w in ("message", "email", "reply", "replied", "hedge")):
        return "vendor_messages"
    if any(w in t for w in ("order", "deliver", "delay", "late", "arriv")):
        return "purchase_orders"
    return "bid_lines"


async def _latest_output(conn, skill_id: str) -> dict | None:
    row = await conn.fetchrow("SELECT output FROM job_steps WHERE skill_id=$1 AND status='done' AND output IS NOT NULL "
                              "ORDER BY finished_at DESC NULLS LAST, created_at DESC LIMIT 1", skill_id)
    return (row["output"] or {}).get("result") if row else None


# ---------------------------------------------------------------- commands
async def _help(conn, chat_id, p, arg="") -> None:
    await tg.send(chat_id, HELP, agent="conductor")


async def _today(conn, chat_id: int, p: Principal, arg="") -> None:
    hide = await _hides_money(conn, p)
    pend = await conn.fetch("SELECT a.id FROM approvals a WHERE a.status='pending' ORDER BY a.created_at LIMIT 10")
    findings = await conn.fetchval("SELECT count(*) FROM findings WHERE status='open'")
    at_risk = await conn.fetchval("SELECT count(*) FROM purchase_orders WHERE status='open' AND promised_date > need_by")
    await tg.send(chat_id, f"<b>Waiting for you: {len(pend)} approval(s)</b>\nOpen findings: {findings}\nOrders at risk: {at_risk}",
                  agent="herald")
    for a in pend:
        await tg.send_approval_card(conn, chat_id, a["id"], hide_money=hide)


def _find_lead(obj, out: dict) -> None:
    """Collect {po_id: (p50, p90)} from a lead_time output of unknown exact shape."""
    if isinstance(obj, dict):
        po = obj.get("po_id")
        p50, p90 = obj.get("p50_date") or obj.get("p50"), obj.get("p90_date") or obj.get("p90")
        if po and p50 and p90:
            out[str(po)] = (str(p50)[:10], str(p90)[:10])
        for v in obj.values():
            _find_lead(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _find_lead(v, out)


async def _orders(conn, chat_id: int, p: Principal, arg="") -> None:
    rows = await conn.fetch("SELECT o.id, o.item, o.need_by, o.promised_date, v.short FROM purchase_orders o "
                            "JOIN vendors v ON v.id=o.vendor_id WHERE o.status='open' ORDER BY o.need_by LIMIT 8")
    lead: dict = {}
    step = await conn.fetchrow("SELECT output FROM job_steps WHERE skill_id='tracker.lead_time' AND status='done' "
                               "ORDER BY created_at DESC LIMIT 1")
    if step and step["output"]:
        _find_lead(step["output"], lead)
    lines = []
    for o in rows:
        late = (o["promised_date"] - o["need_by"]).days
        s = f"{E(o['item'][:40])} (vendor {E(o['short'])}): need {o['need_by']}, promised {o['promised_date']}"
        s += f", {late} days late" if late > 0 else ", on time"
        if str(o["id"]) in lead:
            s += f"\n   P50 {lead[str(o['id'])][0]} → P90 {lead[str(o['id'])][1]}"
        lines.append(s)
    late_n = sum(1 for o in rows if o["promised_date"] > o["need_by"])
    head = f"<b>{len(rows)} open order(s), {late_n} running late</b>" if rows else "<b>No open orders</b>"
    await tg.send(chat_id, "\n".join([head] + lines), agent="tracker")


async def _agents(conn, chat_id: int, p: Principal, arg="") -> None:
    try:
        rows = await conn.fetch("SELECT agent, task, enabled, every_minutes, next_run_at, last_run_at, last_summary "
                                "FROM agent_schedules ORDER BY agent, task")
    except asyncpg.UndefinedTableError:
        await tg.send(chat_id, "<b>Agents are not scheduled yet.</b>", agent="conductor")
        return
    lines = []
    for r in rows[:6]:
        state = f"every {r['every_minutes']} min" if r["enabled"] else "paused"
        last = f" - {E(str(r['last_summary'])[:80])}" if r["last_summary"] else ""
        lines.append(f"{E(r['agent'])}: {E(r['task'])} ({state}){last}")
    await tg.send(chat_id, "\n".join([f"<b>{len(rows)} scheduled agent task(s)</b>"] + lines), agent="conductor")


async def _start_job(conn, chat_id: int, p: Principal, template: str, args: dict, goal: str, reply: str, agent: str = "conductor"):
    from app.jobs import runner
    job = await runner.create_job(conn, template=template, args=args, principal=p, goal=goal)
    await tg.send(chat_id, reply, agent=agent)
    return job


async def _check(conn, chat_id: int, p: Principal, arg="") -> None:
    pkg = await conn.fetchval("SELECT id FROM packages ORDER BY (stage='bids_in') DESC, name LIMIT 1")
    if pkg is None:
        await tg.send(chat_id, "<b>No bid package found.</b>", agent="auditor")
        return
    await _start_job(conn, chat_id, p, "check_bids", {"package_id": str(pkg)}, "Check bids (from Telegram)",
                     "<b>Auditor started.</b>\nI'll message you when it's done.", "auditor")


async def _watch(conn, chat_id: int, p: Principal, arg="") -> None:
    ids = [str(r["id"]) for r in await conn.fetch("SELECT id FROM purchase_orders WHERE status='open'")]
    if not ids:
        await tg.send(chat_id, "<b>No open orders to watch.</b>", agent="tracker")
        return
    await _start_job(conn, chat_id, p, "watch_orders", {"po_ids": ids}, "Watch orders (from Telegram)",
                     f"<b>Tracker started.</b>\nWatching {len(ids)} order(s). I'll message you with what needs a decision.", "tracker")


# ---------------------------------------------------------------- /ask: analysis with chart
def _table_text(rows: list, max_rows: int = 8) -> str:
    """Short monospace table, at most 8 rows and 5 columns."""
    if not rows or not isinstance(rows[0], dict):
        return ""
    cols = list(rows[0].keys())[:5]
    cell = lambda v: str(v if v is not None else "")[:14]
    body = [[cell(r.get(c)) for c in cols] for r in rows[:max_rows]]
    widths = [max(len(c[:14]), *(len(b[i]) for b in body)) for i, c in enumerate(cols)]
    line = lambda vals: "  ".join(v.ljust(widths[i]) for i, v in enumerate(vals)).rstrip()
    out = [line([c[:14] for c in cols])] + [line(b) for b in body]
    if len(rows) > max_rows:
        out.append(f"... {len(rows) - max_rows} more row(s)")
    return "<pre>" + E("\n".join(out)) + "</pre>"


async def _ask_cmd(conn, chat_id: int, p: Principal, arg: str = "") -> None:
    await _ask(conn, chat_id, p, arg)


async def _ask(conn, chat_id: int, p: Principal, question: str, dataset: str | None = None) -> None:
    if not question.strip():
        await tg.send(chat_id, "Ask me something, for example: /ask chart of total price by vendor", agent="conductor")
        return
    from app.jobs import runner
    ds = dataset or _guess_dataset(question)
    job = await runner.create_job(conn, template="single", principal=p, goal="Analysis: " + question[:60],
                                  args={"skill": "conductor.analyze", "input": {"question": question[:500], "dataset": ds}})
    await tg.send(chat_id, "Conductor is on it…", agent="conductor")
    _spawn(_deliver_ask(chat_id, job))


async def _deliver_ask(chat_id: int, job_id) -> None:
    """Wait (up to 120 s) for the analysis job, then send answer, table and chart. Own connection; never raises."""
    import base64
    from app.db.pool import pool
    try:
        async with pool().acquire() as c:
            waited = 0.0
            status = None
            while waited <= WAIT_SECONDS:
                status = await c.fetchval("SELECT status FROM jobs WHERE id=$1", job_id)
                if status in ("done", "failed", "cancelled", "waiting_human"):
                    break
                await asyncio.sleep(POLL_S)
                waited += POLL_S
            out = await c.fetchval("SELECT output FROM job_steps WHERE job_id=$1 AND skill_id='conductor.analyze' ORDER BY created_at LIMIT 1", job_id)
            res = (out or {}).get("result") or {}
            if status not in ("done", "failed", "cancelled", "waiting_human") and not res:
                await tg.send(chat_id, "This is taking longer than 2 minutes. I'll stop waiting; the result will be on the web app.", agent="conductor")
                return
            if res.get("configured") is False:
                await tg.send(chat_id, "The analysis sandbox (E2B) is switched off, so I can't run code on the data right now.", agent="conductor")
                return
            if not res.get("answer"):
                await tg.send(chat_id, "I couldn't work that out. " + E(str((out or {}).get("reason") or "The script failed twice."))[:200],
                              agent="conductor")
                return
            text = E(str(res["answer"])[:900]) + "\n" + _table_text(res.get("table") or [])
            await tg.send(chat_id, text, agent="conductor", conn=c, kind="chart", ref=str(job_id))
            for a in await c.fetch("SELECT content FROM work_artifacts WHERE job_id=$1 AND kind='chart' ORDER BY created_at LIMIT 1", job_id):
                b64 = (a["content"] or {}).get("png_base64")
                if b64:
                    await tg.send_photo(chat_id, base64.b64decode(b64), "Chart", "conductor", conn=c, kind="chart", ref=str(job_id))
    except Exception as e:
        log.warning("telegram ask delivery failed: %s", type(e).__name__)


# ---------------------------------------------------------------- forecast, cartel, spec, pdf
async def _forecast(conn, chat_id: int, p: Principal, arg="") -> None:
    res = await _latest_output(conn, "tracker.lead_time")
    orders = (res or {}).get("orders") or []
    if not orders:
        from app.jobs import runner
        await runner.create_job(conn, template="single", principal=p, goal="Lead-time forecast",
                                args={"skill": "tracker.lead_time", "input": {}})
        await tg.send(chat_id, "I have no forecast yet. I've started one; send /forecast again in a minute.", agent="tracker")
        return
    lines = [f"{E(str(o['item'])[:34])} ({E(str(o['short']))}): {o['p50']} → {o['p90']}, {round(float(o['p_late']) * 100)}% late"
             for o in orders[:8]]
    await tg.send(chat_id, "\n".join(["<b>Arrival forecast</b> (likely P50 → worst-case P90, chance after need-by date)"] + lines),
                  agent="tracker", conn=conn, kind="forecast", ref="dataset:purchase_orders")


async def _cartel(conn, chat_id: int, p: Principal, arg="") -> None:
    res = await _latest_output(conn, "auditor.cartel_lens")
    if not res:
        await tg.send(chat_id, "No cover-bid check has run yet. Send /check to run one.", agent="auditor")
        return
    flagged = res.get("flagged") or []
    claims = res.get("claims") or []
    if flagged:
        text = (f"<b>{len(flagged)} pair(s) flagged: {E(', '.join(flagged))}</b>\n" + E(str(claims[0]["text"]) if claims else "")
                + "\nIndependence not established. Route to compliance; don't contact the vendors about this.")
    else:
        text = f"<b>No pairs flagged</b> ({len(res.get('pairs') or [])} pair(s) checked). No signs of cover bidding."
    await tg.send(chat_id, text, agent="auditor", conn=conn, kind="cartel", ref="dataset:bid_lines")


async def _spec(conn, chat_id: int, p: Principal, arg="") -> None:
    res = await _latest_output(conn, "auditor.compliance")
    if not res or not res.get("summary"):
        await tg.send(chat_id, "No spec check has run yet. Ask the Auditor to wake: /run auditor bid_sweep", agent="auditor")
        return
    lines = [f"{E(str(v))}: {s.get('complies', 0)} comply, {s.get('does_not_comply', 0)} don't, "
             f"{s.get('excluded', 0)} excluded, {s.get('not_stated', 0)} not stated" for v, s in res["summary"].items()]
    await tg.send(chat_id, "\n".join(["<b>Spec compliance by vendor</b>"] + lines), agent="auditor", conn=conn, kind="spec",
                  ref="dataset:bid_lines")


async def _pdf(conn, chat_id: int, p: Principal, arg="") -> None:
    res = await _latest_output(conn, "auditor.bid_leveling")
    if not res:
        await tg.send(chat_id, "No leveling summary yet. Send /check first.", agent="auditor")
        return
    from app.integrations.reports import brand, leveling_pdf
    data = leveling_pdf(res, **brand())
    await tg.send_document(chat_id, data, "bid-leveling-summary.pdf", "Bid leveling summary", "auditor", conn=conn, kind="pdf", ref="")


# ---------------------------------------------------------------- /run and /chase
async def _run(conn, chat_id: int, p: Principal, arg: str = "") -> None:
    from app.agents.scheduler import TASKS, run_task
    role = await conn.fetchval("SELECT r.name FROM users u JOIN roles r ON r.id=u.role_id WHERE u.id=$1", uuid.UUID(p.id))
    if (role or "").lower() not in MANAGER_ROLES:
        await tg.send(chat_id, "Only a procurement manager can wake agents.", agent="conductor")
        return
    words = re.findall(r"[a-z_]+", arg.lower())
    agent = next((AGENT_WORDS[w] for w in words if w in AGENT_WORDS), None)
    if agent is None:
        await tg.send(chat_id, "Which agent? Try: /run tracker watch_orders", agent="conductor")
        return
    options = [t for (a, t) in TASKS if a == agent]
    task = next((t for t in options if t in words or any(part in words for part in t.split("_"))), options[0] if options else None)
    if task is None:
        await tg.send(chat_id, "That agent has no tasks to run.", agent="conductor")
        return
    summary = await run_task(conn, agent, task, "manual", f"asked on Telegram by {p.name}")
    await tg.send(chat_id, E(summary or "Nothing to do right now."), agent=agent)


CHASE_STOP = {"chase", "follow", "up", "followup", "the", "for", "firm", "firmly", "polite", "politely", "please", "on", "order", "orders",
              "with", "about", "a", "an", "of", "to", "late", "all", "my", "delivery", "vendor", "/chase"}


async def _chase(conn, chat_id: int, p: Principal, arg: str = "") -> None:
    words = [w for w in re.findall(r"[a-z0-9]+", arg.lower()) if w not in CHASE_STOP]
    if not words:
        await _watch(conn, chat_id, p)
        return
    pos = await conn.fetch("SELECT o.id, o.item, v.name, v.short FROM purchase_orders o JOIN vendors v ON v.id=o.vendor_id WHERE o.status='open'")
    def score(o) -> float:
        hay = f"{o['item']} {o['name']} {o['short']}".lower()
        hay_words = re.findall(r"[a-z0-9]+", hay)
        return sum(1.0 if w in hay else max((difflib.SequenceMatcher(None, w, h).ratio() for h in hay_words), default=0) for w in words) / len(words)
    best = max(pos, key=score, default=None)
    if best is None or score(best) < 0.6:
        await tg.send(chat_id, "I couldn't find an open order matching that. Try the item name, like /chase busduct", agent="tracker")
        return
    tone = "firm" if "firm" in arg.lower() else "polite"
    await _start_job(conn, chat_id, p, "single", {"skill": "tracker.followups", "input": {"po_id": str(best["id"]), "tone": tone}},
                     f"Chase {best['item']}", f"Drafting a {tone} follow-up for <b>{E(best['item'])}</b>. "
                     "The draft will arrive here for your approval.", "tracker")


# ---------------------------------------------------------------- replies to bot messages
APPROVE_WORDS = {"approve", "approved", "approve it", "yes", "y", "ok", "okay", "send it", "send", "go ahead", "do it", "yes send it", "lgtm"}
REJECT_WORDS = {"reject", "rejected", "reject it", "no", "n", "cancel", "dont send", "don't send", "do not send", "stop"}
SUBJECT_RE = re.compile(r"(?:change|make|set|update|replace)\s+(?:the\s+)?subject(?:\s+line)?\s+(?:to|as|with)\s*[:\"“']?\s*(.+?)[\"”']?\s*(?:[,;]|\.\s|\s+and\s+(?:then\s+)?(?:greet|ask|keep|write|make|add|use)\b|$)",
                        re.I)


def _subject_change(instruction: str) -> tuple[str | None, str]:
    """(new subject or None, instruction without the subject clause)."""
    m = SUBJECT_RE.search(instruction)
    if not m:
        return None, instruction
    return m.group(1).strip().rstrip(".")[:150] or None, (instruction[:m.start()] + " " + instruction[m.end():]).strip()


def _numbers(text: str) -> set[str]:
    text = re.sub(r"(?m)^\s*\d+[.)]\s", "", text)           # list markers are not facts
    return set(re.findall(r"\d[\d,./:-]*\d|\d", text))


def _clean_draft(text: str) -> str:
    t = (text or "").strip()
    t = re.sub(r"^```[a-z]*\n?|\n?```$", "", t).strip()
    t = re.sub(r"^(subject|here is|here's)[^\n]*\n+", "", t, flags=re.I).strip() if t.lower().startswith(("subject:", "here is", "here's")) else t
    return t


async def _on_reply(conn, chat_id: int, user, p: Principal, text: str, row) -> None:
    if row["kind"] == "approval":
        try:
            aid = uuid.UUID(row["ref"])
        except (ValueError, TypeError):
            return
        norm = re.sub(r"[^a-z' ]", "", text.lower()).strip()
        if norm in APPROVE_WORDS or norm in REJECT_WORDS:
            await _decide_by_reply(conn, chat_id, user, p, aid, norm in APPROVE_WORDS)
        else:
            await _revise(conn, chat_id, user, p, aid, text)
        return
    # a chart / forecast / report: the reply is a new question about the same data
    ref = row["ref"] or ""
    dataset = ref.split(":", 1)[1] if ref.startswith("dataset:") else None
    if dataset is None and ref:
        try:
            inp = await conn.fetchval("SELECT input FROM job_steps WHERE job_id=$1 AND skill_id='conductor.analyze' LIMIT 1", uuid.UUID(ref))
            dataset = (inp or {}).get("dataset")
        except (ValueError, asyncpg.PostgresError):
            dataset = None
    await _ask(conn, chat_id, p, text, dataset if dataset in ("bid_lines", "purchase_orders", "vendor_messages") else None)


async def _decide_by_reply(conn, chat_id: int, user, p: Principal, aid: uuid.UUID, approve: bool) -> None:
    from app.jobs.approvals import decide_approval
    try:
        res = await decide_approval(conn, aid, p, "approve" if approve else "reject", reason="via Telegram reply")
    except LookupError:
        await tg.send(chat_id, "That approval no longer exists.", agent="herald")
        return
    except PermissionError:
        await tg.send(chat_id, "You can't approve this (needs level 3).", agent="herald")
        return
    if res.get("note") == "already decided":
        await tg.send(chat_id, "Already decided.", agent="herald")
        return
    await tg.send(chat_id, ("✅ Approved" if approve else "❌ Rejected") + f" by {E(user['name'])}", agent="herald")


async def _revise(conn, chat_id: int, user, p: Principal, aid: uuid.UUID, instruction: str) -> None:
    """Rewrite the draft behind an approval card as asked, then send it again for approval."""
    from app.db import ledger
    from app.harness.core import access_level
    from app.llm import router
    a = await conn.fetchrow("SELECT a.status, a.payload, f.skill_id FROM approvals a LEFT JOIN findings f ON f.id=a.finding_id "
                            "WHERE a.id=$1", aid)
    if a is None:
        await tg.send(chat_id, "That approval no longer exists.", agent="herald")
        return
    skill = a["skill_id"] or ""
    agent = skill.split(".")[0] if skill else "herald"
    if a["status"] != "pending":
        await tg.send(chat_id, "That draft was already decided, so I can't change it.", agent=agent)
        return
    if not skill or await access_level(conn, p, skill) < 2:
        await tg.send(chat_id, "You can't edit this draft; your role can only view it.", agent=agent)
        return
    payload = dict(a["payload"] or {})
    old = str(payload.get("text") or "")
    if not old:
        await tg.send(chat_id, "This card has no message text to rewrite.", agent=agent)
        return
    new_subject, rest = _subject_change(instruction)
    only_subject = new_subject is not None and len(re.sub(r"[\W_]|\band\b", "", rest, flags=re.I)) < 3
    new_text = old
    if not only_subject:
        res = await router.complete(
            task="revise_draft", conn=conn, skill_id=skill, fallback="", max_tokens=500,
            messages=[{"role": "system", "content": "You rewrite a short business email body exactly as the user asks. Keep every fact "
                       "(dates, amounts, quantities, item names, vendor names). NEVER invent or change numbers or dates. Do not add a subject line. "
                       "Reply with ONLY the new email body."},
                      {"role": "user", "content": f"Current draft:\n{old}\n\nInstruction: {rest[:400]}"}])
        cand = "" if res.get("fallback_used") else _clean_draft(res.get("text", ""))
        if not cand:
            await tg.send(chat_id, "I couldn't rewrite it right now, so the draft is unchanged.", agent=agent)
            return
        if not _numbers(cand) <= _numbers(old) | _numbers(instruction):
            await tg.send(chat_id, "The rewrite changed the numbers or dates, so I dropped it. The draft is unchanged.", agent=agent)
            return
        new_text = cand
    payload["text"] = new_text
    if new_subject:
        payload["subject"] = new_subject
    async with conn.transaction():
        await conn.execute("UPDATE approvals SET payload=$2 WHERE id=$1 AND status='pending'", aid, payload)
        await ledger.append(conn, actor_type="user", actor_id=p.id, event_type="draft_revised", subject=str(aid),
                            payload={"by": user["name"], "instruction": instruction[:300], "subject_changed": bool(new_subject), "via": "telegram"})
    await tg.send(chat_id, "Rewritten as you asked. Please check it:", agent=agent)
    await tg.send_approval_card(conn, chat_id, aid)


# ---------------------------------------------------------------- buttons
async def _on_callback(conn, cq: dict) -> None:
    cid = cq.get("id")
    msg = cq.get("message") or {}
    chat_id = (msg.get("chat") or {}).get("id")
    data = cq.get("data") or ""
    user = await _linked_user(conn, chat_id) if chat_id else None
    if user is None:
        await tg.api("answerCallbackQuery", callback_query_id=cid, text="Link this chat first.")
        return
    m = re.fullmatch(r"(ap|rj):([0-9a-fA-F-]{36})", data)
    if not m:
        await tg.api("answerCallbackQuery", callback_query_id=cid, text="Unknown button.")
        return
    approve = m.group(1) == "ap"
    p = Principal("user", str(user["id"]), str(user["role_id"]), user["name"])
    from app.jobs.approvals import decide_approval
    try:
        res = await decide_approval(conn, uuid.UUID(m.group(2)), p, "approve" if approve else "reject", reason="via Telegram")
    except LookupError:
        await tg.api("answerCallbackQuery", callback_query_id=cid, text="That approval no longer exists.")
        return
    except PermissionError:
        await tg.api("answerCallbackQuery", callback_query_id=cid, text="You can't approve this (needs level 3).", show_alert=True)
        return
    if res.get("note") == "already decided":
        await tg.api("answerCallbackQuery", callback_query_id=cid, text="Already decided")
        return
    word = "✅ Approved" if approve else "❌ Rejected"
    await tg.api("answerCallbackQuery", callback_query_id=cid, text=word.split(" ", 1)[1])
    await tg.api("editMessageText", chat_id=chat_id, message_id=msg.get("message_id"), parse_mode="HTML",
                 text=E(msg.get("text") or "") + f"\n\n{word} by {E(user['name'])}", reply_markup={"inline_keyboard": []})

# ---------------------------------------------------------------- delivery drivers share their location
async def _driver_start(conn, chat_id: int, code: str, sender: dict) -> None:
    """/start trk_<code> from a driver: no account needed, the code ties this chat to one order."""
    row = await conn.fetchrow("SELECT l.id, o.item FROM tracking_links l JOIN purchase_orders o ON o.id=l.po_id WHERE l.code=$1", code.lower())
    if row is None:
        await tg.send(chat_id, "This tracking link is not valid any more. Please ask the site team for a new one.", agent="tracker")
        return
    name = " ".join(x for x in (sender.get("first_name"), sender.get("last_name")) if x) or sender.get("username")
    await conn.execute("UPDATE tracking_links SET chat_id=$2, driver_name=COALESCE($3, driver_name) WHERE id=$1", row["id"], chat_id, name)
    from app.integrations.tracking import site
    await tg.api("sendMessage", chat_id=chat_id, parse_mode="HTML",
                 text=(f"{tg.header('tracker')}\nThanks! You are delivering <b>{E(row['item'])}</b> to {E(site()['name'])}.\n"
                       "Tap the button below to share your location. For live tracking: 📎 → Location → <b>Share My Live Location</b>."),
                 reply_markup={"keyboard": [[{"text": "📍 Share my location", "request_location": True}]],
                               "resize_keyboard": True, "one_time_keyboard": True})


async def _driver_location(conn, chat_id: int, msg: dict, live: bool) -> None:
    from app.integrations import tracking
    loc = msg["location"]
    link = await conn.fetchrow("SELECT id, po_id FROM tracking_links WHERE chat_id=$1 ORDER BY last_seen_at DESC NULLS LAST, created_at DESC LIMIT 1", chat_id)
    if link is None:
        if await _linked_user(conn, chat_id) is None:
            await tg.send(chat_id, "I don't know which delivery this is for. Please open the link the site team sent you.", agent="tracker")
        return
    if not tracking.valid(loc.get("latitude"), loc.get("longitude")):
        return
    first = await tracking.add_ping(conn, link["id"], link["po_id"], loc["latitude"], loc["longitude"],
                                    "telegram_live" if live else "telegram", loc.get("horizontal_accuracy"))
    if first or not live:
        d = tracking.distance_to_site(loc["latitude"], loc["longitude"])
        await tg.send(chat_id, f"Got it ✓ You are about {d['km']:.0f} km from site. Safe driving!", agent="tracker")


async def _locate(conn, chat_id: int, p: Principal, arg: str = "") -> None:
    """Buyer asks for a driver link: /locate busduct"""
    from app.integrations import tracking
    words = [w for w in re.findall(r"[a-z0-9]+", arg.lower()) if w not in CHASE_STOP | {"locate", "location", "driver", "truck", "where", "is", "track"}]
    pos = await conn.fetch("SELECT o.id, o.item, v.name, v.short FROM purchase_orders o JOIN vendors v ON v.id=o.vendor_id WHERE o.status='open'")
    def score(o) -> float:
        hay = f"{o['item']} {o['name']} {o['short']}".lower()
        hw = re.findall(r"[a-z0-9]+", hay)
        return sum(1.0 if w in hay else max((difflib.SequenceMatcher(None, w, h).ratio() for h in hw), default=0) for w in words) / max(len(words), 1)
    best = max(pos, key=score, default=None) if words else None
    if best is None or score(best) < 0.6:
        names = ", ".join(E(o["item"]) for o in pos[:5])
        await tg.send(chat_id, f"Which order? Try /locate busduct. Open orders: {names}", agent="tracker")
        return
    res = await tracking.ensure_link(conn, best["id"])
    await tg.send(chat_id, f"<b>Send this to the driver of {E(best['item'])}:</b>\n\n{E(res['message'])}", agent="tracker")
