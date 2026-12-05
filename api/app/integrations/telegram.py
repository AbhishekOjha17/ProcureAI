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


async def send(chat_id: int, text: str, buttons: list[list[dict]] | None = None) -> dict:
    params: dict = {"chat_id": chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
    if buttons:
        params["reply_markup"] = {"inline_keyboard": buttons}
    return await api("sendMessage", **params)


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
async def notify(conn, text: str, *, approval_id: uuid.UUID | None = None, roles: list[str] | None = None) -> int:
    """Send to every linked chat (optionally only users whose role name is in roles). Never raises."""
    if not configured():
        return 0
    try:
        rows = await conn.fetch(
            "SELECT l.chat_id FROM telegram_links l JOIN users u ON u.id=l.user_id JOIN roles r ON r.id=u.role_id "
            "WHERE $1::text[] IS NULL OR r.name = ANY($1::text[])", roles)
        sent = 0
        for row in rows:
            res = await send(row["chat_id"], text, approval_buttons(approval_id) if approval_id else None)
            sent += 1 if res["ok"] else 0
        return sent
    except Exception as e:
        log.warning("telegram notify failed: %s", type(e).__name__)
        return 0


async def notify_approval(conn, approval_id) -> int:
    """Push one pending approval, with buttons, to roles that have level 3 on the finding's skill."""
    import html
    try:
        aid = uuid.UUID(str(approval_id))
        a = await conn.fetchrow("SELECT a.action, a.payload, a.amount_inr, f.skill_id, f.title FROM approvals a "
                                "LEFT JOIN findings f ON f.id=a.finding_id WHERE a.id=$1", aid)
        if a is None:
            return 0
        payload = a["payload"] or {}
        lines = [f"<b>Approval needed: {html.escape(a['action'])}</b>"]
        if a["title"]:
            lines.append(html.escape(a["title"]))
        if payload.get("to"):
            lines.append("To: " + html.escape(str(payload["to"])))
        if payload.get("text"):
            lines.append(html.escape(str(payload["text"])[:300]))
        if a["amount_inr"] and a["amount_inr"] > 0:
            lines.append(f"Amount: INR {int(a['amount_inr']):,}")
        roles = None
        if a["skill_id"]:
            roles = [r["name"] for r in await conn.fetch(
                "SELECT r.name FROM role_skill_access x JOIN roles r ON r.id=x.role_id WHERE x.skill_id=$1 AND x.level>=3",
                a["skill_id"])]
        return await notify(conn, "\n".join(lines), approval_id=aid, roles=roles)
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
        await api("setWebhook", url=f"{base.rstrip('/')}/api/v1/telegram/webhook/{secret}")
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
