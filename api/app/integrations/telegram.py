"""Telegram Bot API over HTTPS (httpx only): API helper, link codes, push alerts and the polling loop.

The bot token sits inside the request URL, so it is never logged or returned: on errors we log only the
exception type and the method name.
"""
from __future__ import annotations

import asyncio
import logging
import secrets
import uuid
from datetime import datetime, timedelta, timezone

import httpx

from app.config import settings

log = logging.getLogger("telegram")
# httpx logs every request URL at INFO, and our URL contains the bot token: keep it quiet
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"      # no 0 O 1 I
CODE_MINUTES = 15
_username: dict = {"value": None}


def _client(timeout: float = 30) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=timeout)


def _token() -> str:
    return getattr(settings(), "telegram_bot_token", "") or ""


def configured() -> bool:
    return bool(_token())


async def api(method: str, _timeout: float = 30, **params) -> dict:
    """POST one Bot API method. Returns the 'result' value wrapped as {"ok": bool, "result": ...}; never raises."""
    if not configured():
        return {"ok": False, "result": None, "error": "not configured"}
    try:
        async with _client(_timeout) as c:
            r = await c.post(f"https://api.telegram.org/bot{_token()}/{method}", json=params)
        data = r.json()
        return {"ok": bool(data.get("ok")), "result": data.get("result"), "error": data.get("description")}
    except Exception as e:                                   # network, bad JSON ...
        log.warning("telegram %s failed: %s", method, type(e).__name__)
        return {"ok": False, "result": None, "error": type(e).__name__}


AGENTS = {"conductor": ("🟣", "Conductor"), "auditor": ("🔵", "Auditor"), "tracker": ("🟠", "Tracker"),
          "scout": ("🟢", "Scout"), "herald": ("🔴", "Herald"), "receiver": ("⚪", "Receiver")}


def header(agent: str = "herald", extra: str = "") -> str:
    """First line of every bot message: who is speaking."""
    emoji, name = AGENTS.get((agent or "herald").lower(), AGENTS["herald"])
    return f"<b>{emoji} {name}{' · ' + extra if extra else ''}</b>"


async def remember(conn, chat_id: int, message_id, kind: str, ref: str | None) -> None:
    """Remember what a bot message was about, so a reply to it can be understood. Never raises."""
    if conn is None or not message_id:
        return
    try:
        await conn.execute(
            "INSERT INTO telegram_messages (chat_id, message_id, kind, ref) VALUES ($1,$2,$3,$4) "
            "ON CONFLICT (chat_id, message_id) DO UPDATE SET kind=EXCLUDED.kind, ref=EXCLUDED.ref", chat_id, int(message_id), kind, ref)
    except Exception as e:
        log.warning("telegram remember failed: %s", type(e).__name__)


def _msg_id(res: dict):
    r = res.get("result")
    return r.get("message_id") if isinstance(r, dict) else None


async def send(chat_id: int, text: str, buttons: list[list[dict]] | None = None, agent: str = "herald", *,
               extra: str = "", conn=None, kind: str | None = None, ref: str | None = None, reply_to: int | None = None) -> dict:
    """Send one message, first line = the speaking agent. With conn + kind the message is remembered for replies."""
    params: dict = {"chat_id": chat_id, "text": f"{header(agent, extra)}\n{text}", "parse_mode": "HTML",
                    "disable_web_page_preview": True}
    if buttons:
        params["reply_markup"] = {"inline_keyboard": buttons}
    if reply_to:
        params["reply_to_message_id"] = reply_to
    res = await api("sendMessage", **params)
    if res["ok"] and kind:
        await remember(conn, chat_id, _msg_id(res), kind, ref)
    return res


async def _upload(method: str, field: str, chat_id: int, data: bytes, filename: str, mime: str, caption: str) -> dict:
    """multipart upload (sendPhoto / sendDocument). Never raises."""
    if not configured():
        return {"ok": False, "result": None, "error": "not configured"}
    try:
        async with _client(60) as c:
            r = await c.post(f"https://api.telegram.org/bot{_token()}/{method}",
                             data={"chat_id": str(chat_id), "caption": caption[:1000], "parse_mode": "HTML"},
                             files={field: (filename, data, mime)})
        j = r.json()
        return {"ok": bool(j.get("ok")), "result": j.get("result"), "error": j.get("description")}
    except Exception as e:
        log.warning("telegram %s failed: %s", method, type(e).__name__)
        return {"ok": False, "result": None, "error": type(e).__name__}


async def send_photo(chat_id: int, png: bytes, caption: str = "", agent: str = "conductor", *, conn=None,
                     kind: str | None = None, ref: str | None = None) -> dict:
    res = await _upload("sendPhoto", "photo", chat_id, png, "chart.png", "image/png", f"{header(agent)}\n{caption}")
    if res["ok"] and kind:
        await remember(conn, chat_id, _msg_id(res), kind, ref)
    return res


async def send_document(chat_id: int, data: bytes, filename: str, caption: str = "", agent: str = "auditor", *, conn=None,
                        kind: str | None = None, ref: str | None = None) -> dict:
    res = await _upload("sendDocument", "document", chat_id, data, filename, "application/pdf", f"{header(agent)}\n{caption}")
    if res["ok"] and kind:
        await remember(conn, chat_id, _msg_id(res), kind, ref)
    return res


async def download_file(file_id: str) -> bytes | None:
    """Telegram getFile + download. The URL holds the token: never logged."""
    info = await api("getFile", file_id=file_id)
    path = (info.get("result") or {}).get("file_path") if info["ok"] else None
    if not path:
        return None
    try:
        async with _client(60) as c:
            r = await c.get(f"https://api.telegram.org/file/bot{_token()}/{path}")
        return r.content if r.status_code == 200 else None
    except Exception as e:
        log.warning("telegram download failed: %s", type(e).__name__)
        return None


def approval_buttons(approval_id) -> list[list[dict]]:
    return [[{"text": "Approve", "callback_data": f"ap:{approval_id}"},
             {"text": "Reject", "callback_data": f"rj:{approval_id}"}]]


async def bot_username() -> str | None:
    if _username["value"]:
        return _username["value"]
    r = await api("getMe")
    if r["ok"] and r["result"]:
        _username["value"] = r["result"].get("username")
    return _username["value"]


# ---------------------------------------------------------------- link codes
async def new_link_code(conn, user_id) -> str:
    """6-char code valid 15 minutes. Only one live code per user: older ones are removed."""
    uid = uuid.UUID(str(user_id))
    code = "".join(secrets.choice(ALPHABET) for _ in range(6))
    exp = datetime.now(timezone.utc) + timedelta(minutes=CODE_MINUTES)
    async with conn.transaction():
        await conn.execute("DELETE FROM telegram_link_codes WHERE user_id=$1 OR expires_at < now()", uid)
        await conn.execute("INSERT INTO telegram_link_codes (code, user_id, expires_at) VALUES ($1,$2,$3)", code, uid, exp)
    return code


# ---------------------------------------------------------------- push
async def _chats(conn, roles: list[str] | None) -> list[int]:
    rows = await conn.fetch(
        "SELECT l.chat_id FROM telegram_links l JOIN users u ON u.id=l.user_id JOIN roles r ON r.id=u.role_id "
        "WHERE $1::text[] IS NULL OR r.name = ANY($1::text[])", roles)
    return [r["chat_id"] for r in rows]


async def notify(conn, text: str, *, approval_id: uuid.UUID | None = None, roles: list[str] | None = None,
                 agent: str = "herald", extra: str = "") -> int:
    """Send to every linked chat (optionally only users whose role name is in roles). Never raises."""
    if not configured():
        return 0
    try:
        sent = 0
        for chat in await _chats(conn, roles):
            res = await send(chat, text, approval_buttons(approval_id) if approval_id else None, agent, extra=extra, conn=conn,
                             kind="approval" if approval_id else "note", ref=str(approval_id) if approval_id else agent)
            sent += 1 if res["ok"] else 0
        return sent
    except Exception as e:
        log.warning("telegram notify failed: %s", type(e).__name__)
        return 0


async def agent_say(conn, agent: str, text: str, *, roles: list[str] | None = None, photo: bytes | None = None,
                    buttons: list[list[dict]] | None = None) -> int:
    """An agent speaks first (scheduler calls this). `text` is HTML-safe text. Returns how many chats got it."""
    if not configured():
        return 0
    try:
        sent = 0
        for chat in await _chats(conn, roles):
            if photo:
                res = await send_photo(chat, photo, text, agent, conn=conn, kind="note", ref=agent)
            else:
                res = await send(chat, text, buttons, agent, conn=conn, kind="note", ref=agent)
            sent += 1 if res["ok"] else 0
        return sent
    except Exception as e:
        log.warning("telegram agent_say failed: %s", type(e).__name__)
        return 0


async def approval_card(conn, approval_id, *, hide_money: bool = False) -> tuple[str, str] | None:
    """(agent, html text) for one approval; None if it does not exist."""
    import html
    a = await conn.fetchrow("SELECT a.action, a.payload, a.amount_inr, f.skill_id, f.title FROM approvals a "
                            "LEFT JOIN findings f ON f.id=a.finding_id WHERE a.id=$1", uuid.UUID(str(approval_id)))
    if a is None:
        return None
    agent = (a["skill_id"] or "herald").split(".")[0]
    payload = a["payload"] or {}
    lines = [f"<b>{html.escape(a['action'])}</b>"]
    if a["title"]:
        lines.append(html.escape(a["title"]))
    if payload.get("to"):
        lines.append("To: " + html.escape(str(payload["to"])))
    if payload.get("subject"):
        lines.append("Subject: " + html.escape(str(payload["subject"])))
    if payload.get("text"):
        lines.append(html.escape(str(payload["text"])[:600]))
    if a["amount_inr"] and a["amount_inr"] > 0 and not hide_money:
        lines.append(f"Amount: INR {int(a['amount_inr']):,}")
    lines.append("<i>Reply to this message to change the draft, or reply \"approve\".</i>")
    return agent, "\n".join(lines)


async def send_approval_card(conn, chat_id: int, approval_id, *, hide_money: bool = False) -> dict:
    card = await approval_card(conn, approval_id, hide_money=hide_money)
    if card is None:
        return {"ok": False, "result": None, "error": "missing"}
    agent, text = card
    return await send(chat_id, text, approval_buttons(approval_id), agent, extra="needs your approval", conn=conn,
                      kind="approval", ref=str(approval_id))


async def notify_approval(conn, approval_id) -> int:
    """Push one pending approval, with buttons, to roles that have level 3 on the finding's skill."""
    if not configured():
        return 0
    try:
        aid = uuid.UUID(str(approval_id))
        skill = await conn.fetchval("SELECT f.skill_id FROM approvals a LEFT JOIN findings f ON f.id=a.finding_id WHERE a.id=$1", aid)
        roles = None
        if skill:
            roles = [r["name"] for r in await conn.fetch(
                "SELECT r.name FROM role_skill_access x JOIN roles r ON r.id=x.role_id WHERE x.skill_id=$1 AND x.level>=3", skill)]
        sent = 0
        for chat in await _chats(conn, roles):
            sent += 1 if (await send_approval_card(conn, chat, aid))["ok"] else 0
        return sent
    except Exception as e:
        log.warning("telegram notify_approval failed: %s", type(e).__name__)
        return 0


# ---------------------------------------------------------------- loop
async def telegram_loop(stop: asyncio.Event) -> None:
    """Webhook mode when both TELEGRAM_WEBHOOK_SECRET and PUBLIC_BASE_URL are set, else long-poll getUpdates."""
    if not configured():
        return
    from app.agents.telegram_bot import handle_update
    from app.db.pool import pool
    s = settings()
    secret = getattr(s, "telegram_webhook_secret", "") or ""
    base = getattr(s, "public_base_url", "") or ""
    if secret and base:
        await api("setWebhook", url=f"{base.rstrip('/')}/api/v1/telegram/webhook/{secret}",
                  allowed_updates=["message", "edited_message", "callback_query"])
        return
    await api("deleteWebhook")                                # polling and a webhook cannot coexist
    offset = 0
    while not stop.is_set():
        res = await api("getUpdates", _timeout=35, offset=offset, timeout=25, allowed_updates=["message", "callback_query"])
        if not res["ok"]:
            try:
                await asyncio.wait_for(stop.wait(), timeout=5)
            except asyncio.TimeoutError:
                pass
            continue
        for upd in res["result"] or []:
            offset = max(offset, int(upd.get("update_id", 0)) + 1)
            try:
                async with pool().acquire() as c:
                    await handle_update(c, upd)
            except Exception as e:
                log.warning("telegram update failed: %s", type(e).__name__)
