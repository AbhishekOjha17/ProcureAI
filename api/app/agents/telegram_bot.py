"""Telegram front door: link a chat to a user, then talk to the agents in plain words.

Everything runs as the linked person (same role, same data scopes) and approvals go through the same
`decide_approval` function the web app uses, so the checks are identical.
"""
from __future__ import annotations

import html
import logging
import re
import uuid

import asyncpg

from app.harness.core import Forbidden, Principal
from app.integrations import telegram as tg

log = logging.getLogger("telegram.bot")

LINK_FIRST = "Link this chat first: in Countercheck open Connect → Telegram and send /start CODE"
HELP = ("<b>What I can do</b>\n"
        "/today - approvals waiting for you\n"
        "/orders - open orders and delays\n"
        "/agents - what the agents are doing\n"
        "/check - audit the bids   /watch - chase late orders")
INTENTS = {"today", "orders", "agents", "check", "watch", "help"}
E = html.escape


# ---------------------------------------------------------------- entry point
async def handle_update(conn, update: dict) -> None:
    """One Telegram update: a message (command or text) or a button tap. Never raises to the caller for user errors."""
    if update.get("callback_query"):
        await _on_callback(conn, update["callback_query"])
        return
    msg = update.get("message")
    if not msg or not msg.get("text"):
        return
    chat_id = msg["chat"]["id"]
    text = msg["text"].strip()
    if text.split()[0].split("@")[0].lower() == "/start":
        parts = text.split()
        await _link(conn, chat_id, parts[1] if len(parts) > 1 else "", (msg.get("from") or {}).get("username"))
        return
    user = await _linked_user(conn, chat_id)
    if user is None:
        await tg.send(chat_id, E(LINK_FIRST))
        return
    if text.split()[0].split("@")[0].lower() == "/stop":
        await conn.execute("DELETE FROM telegram_links WHERE chat_id=$1", chat_id)
        await tg.send(chat_id, "<b>Unlinked.</b>\nSend /start CODE to link again.")
        return
    p = Principal("user", str(user["id"]), str(user["role_id"]), user["name"])
    intent = await _intent(conn, text)
    try:
        await {"today": _today, "orders": _orders, "agents": _agents, "check": _check, "watch": _watch}.get(intent, _help)(conn, chat_id, p)
    except (PermissionError, Forbidden, ValueError):
        await tg.send(chat_id, "Your role can't start that.")


# ---------------------------------------------------------------- linking and identity
async def _linked_user(conn, chat_id: int):
    return await conn.fetchrow("SELECT u.id, u.name, u.role_id FROM telegram_links l JOIN users u ON u.id=l.user_id "
                               "WHERE l.chat_id=$1", chat_id)


async def _link(conn, chat_id: int, code: str, username: str | None) -> None:
    code = code.strip().upper()
    row = await conn.fetchrow("SELECT user_id FROM telegram_link_codes WHERE code=$1 AND expires_at > now()", code) if code else None
    if row is None:
        await tg.send(chat_id, E("That code is wrong or expired. Get a new one in Countercheck: Connect → Telegram."))
        return
    async with conn.transaction():
        await conn.execute("DELETE FROM telegram_link_codes WHERE code=$1", code)
        await conn.execute("INSERT INTO telegram_links (chat_id, user_id, username) VALUES ($1,$2,$3) "
                           "ON CONFLICT (chat_id) DO UPDATE SET user_id=EXCLUDED.user_id, username=EXCLUDED.username, linked_at=now()",
                           chat_id, row["user_id"], username)
    u = await conn.fetchrow("SELECT u.name, r.name role FROM users u JOIN roles r ON r.id=u.role_id WHERE u.id=$1", row["user_id"])
    await tg.send(chat_id, f"<b>Linked as {E(u['name'])} ({E(u['role'])})</b>\nTry /today, /orders or /help.")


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
        from app.llm.router import complete
        res = await complete(task="telegram_intent", conn=conn, skill_id="telegram.intent", fallback="help", max_tokens=20,
                             messages=[{"role": "system", "content": "Reply with ONE word from: today, orders, agents, check, watch, help. "
                                        "today=pending approvals, orders=deliveries, agents=agent status, check=audit bids, watch=chase late orders."},
                                       {"role": "user", "content": text[:300]}])
        m = re.search(r"[a-z]+", str(res.get("text", "")).lower())
        word = m.group(0) if m else ""
    except Exception as e:
        log.warning("intent llm failed: %s", type(e).__name__)
    return word if word in INTENTS else _keywords(text)


def _keywords(text: str) -> str:
    t = text.lower()
    has = lambda *ws: any(w in t for w in ws)
    if has("chase", "follow up", "follow-up", "watch"):
        return "watch"
    if has("wait", "pending", "approv", "today", "todo"):
        return "today"
    if has("agent", "status", "who is working", "working"):
        return "agents"
    if has("bid", "audit"):
        return "check"
    if has("order", "deliver", "late", "slip"):
        return "orders"
    if has("check"):
        return "check"
    return "help"


# ---------------------------------------------------------------- commands
async def _help(conn, chat_id, p) -> None:
    await tg.send(chat_id, HELP)


async def _today(conn, chat_id: int, p: Principal) -> None:
    hide = await _hides_money(conn, p)
    pend = await conn.fetch("SELECT a.id, a.action, a.payload, a.amount_inr, f.title FROM approvals a "
                            "LEFT JOIN findings f ON f.id=a.finding_id WHERE a.status='pending' ORDER BY a.created_at LIMIT 10")
    findings = await conn.fetchval("SELECT count(*) FROM findings WHERE status='open'")
    at_risk = await conn.fetchval("SELECT count(*) FROM purchase_orders WHERE status='open' AND promised_date > need_by")
    await tg.send(chat_id, f"<b>Waiting for you: {len(pend)} approval(s)</b>\nOpen findings: {findings}\nOrders at risk: {at_risk}")
    for a in pend:
        pl = a["payload"] or {}
        lines = [f"<b>{E(a['action'])}</b>"]
        if a["title"]:
            lines.append(E(a["title"]))
        if pl.get("to"):
            lines.append("To: " + E(str(pl["to"])))
        if pl.get("text"):
            lines.append(E(str(pl["text"])[:300]))
        if a["amount_inr"] and a["amount_inr"] > 0 and not hide:
            lines.append(f"Amount: INR {int(a['amount_inr']):,}")
        await tg.send(chat_id, "\n".join(lines), tg.approval_buttons(a["id"]))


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


async def _orders(conn, chat_id: int, p: Principal) -> None:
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
    await tg.send(chat_id, "\n".join([head] + lines))


async def _agents(conn, chat_id: int, p: Principal) -> None:
    try:
        rows = await conn.fetch("SELECT agent, task, enabled, every_minutes, next_run_at, last_run_at, last_summary "
                                "FROM agent_schedules ORDER BY agent, task")
    except asyncpg.UndefinedTableError:
        await tg.send(chat_id, "<b>Agents are not scheduled yet.</b>")
        return
    lines = []
    for r in rows[:6]:
        state = f"every {r['every_minutes']} min" if r["enabled"] else "paused"
        last = f" - {E(str(r['last_summary'])[:80])}" if r["last_summary"] else ""
        lines.append(f"{E(r['agent'])}: {E(r['task'])} ({state}){last}")
    await tg.send(chat_id, "\n".join([f"<b>{len(rows)} scheduled agent task(s)</b>"] + lines))


async def _start_job(conn, chat_id: int, p: Principal, template: str, args: dict, goal: str, reply: str) -> None:
    from app.jobs import runner
    await runner.create_job(conn, template=template, args=args, principal=p, goal=goal)
    await tg.send(chat_id, reply)


async def _check(conn, chat_id: int, p: Principal) -> None:
    pkg = await conn.fetchval("SELECT id FROM packages ORDER BY (stage='bids_in') DESC, name LIMIT 1")
    if pkg is None:
        await tg.send(chat_id, "<b>No bid package found.</b>")
        return
    await _start_job(conn, chat_id, p, "check_bids", {"package_id": str(pkg)}, "Check bids (from Telegram)",
                     "<b>Auditor started.</b>\nI'll message you when it's done.")


async def _watch(conn, chat_id: int, p: Principal) -> None:
    ids = [str(r["id"]) for r in await conn.fetch("SELECT id FROM purchase_orders WHERE status='open'")]
    if not ids:
        await tg.send(chat_id, "<b>No open orders to watch.</b>")
        return
    await _start_job(conn, chat_id, p, "watch_orders", {"po_ids": ids}, "Watch orders (from Telegram)",
                     f"<b>Tracker started.</b>\nWatching {len(ids)} order(s). I'll message you with what needs a decision.")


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
