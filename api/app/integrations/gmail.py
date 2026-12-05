"""Gmail over HTTPS (httpx only). Sends are limited to an allow-list; replies are polled by thread id."""
from __future__ import annotations

import asyncio
import base64
import logging
import re
import time
import uuid
from email.message import EmailMessage
from email.utils import parseaddr

import httpx

from app.config import settings

log = logging.getLogger("gmail")

TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://gmail.googleapis.com/gmail/v1/users/me"

_token: dict = {"value": None, "expires": 0.0}


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=30)


def configured() -> bool:
    s = settings()
    return bool(s.gmail_client_id and s.gmail_client_secret and s.gmail_refresh_token and s.gmail_sender)


async def _access_token() -> str:
    """Refresh-token grant; the token is cached until about 60 s before it expires."""
    if _token["value"] and time.time() < _token["expires"] - 60:
        return _token["value"]
    s = settings()
    async with _client() as c:
        r = await c.post(TOKEN_URL, data={"grant_type": "refresh_token", "client_id": s.gmail_client_id,
                                          "client_secret": s.gmail_client_secret, "refresh_token": s.gmail_refresh_token})
    if r.status_code != 200:
        raise RuntimeError(f"Gmail token refresh failed (HTTP {r.status_code})")
    data = r.json()
    _token["value"] = data["access_token"]
    _token["expires"] = time.time() + int(data.get("expires_in", 3600))
    return _token["value"]


def _result(status: str, reason: str | None = None, message_id: str | None = None, thread_id: str | None = None) -> dict:
    return {"status": status, "message_id": message_id, "thread_id": thread_id, "reason": reason}


async def send_email(to: str, subject: str, body: str, *, thread_id: str | None = None,
                     in_reply_to: str | None = None, attachments: list[tuple[str, bytes, str]] | None = None) -> dict:
    """attachments: (filename, bytes, mime type). Every email gets the company banner (HTML) plus a plain-text copy."""
    # hard safety rule: only allow-listed recipients; an empty list blocks everything
    if (to or "").strip().lower() not in settings().allowed_recipients():
        return _result("blocked", "recipient not in EMAIL_ALLOWED_TO")
    if not configured():
        return _result("not_configured", "Gmail credentials not set")
    try:
        msg = EmailMessage()
        msg["From"] = settings().gmail_sender
        msg["To"] = to.strip()
        msg["Subject"] = subject
        if in_reply_to:
            msg["In-Reply-To"] = in_reply_to
            msg["References"] = in_reply_to
        from app.integrations.reports import brand, email_html
        b = brand()
        msg.set_content(f"{body}\n\n--\n{b['company']} · {b['team']} · {b['address']}")
        msg.add_alternative(email_html(body), subtype="html")
        for name, data, mime in attachments or []:
            main, _, sub = (mime or "application/octet-stream").partition("/")
            msg.add_attachment(data, maintype=main, subtype=sub or "octet-stream", filename=name)
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        payload: dict = {"raw": raw}
        if thread_id:
            payload["threadId"] = thread_id
        token = await _access_token()
        async with _client() as c:
            r = await c.post(f"{API}/messages/send", json=payload, headers={"Authorization": f"Bearer {token}"})
        if r.status_code != 200:
            return _result("error", f"Gmail send failed (HTTP {r.status_code})")
        d = r.json()
        return _result("sent", None, d.get("id"), d.get("threadId"))
    except Exception as e:  # noqa: BLE001
        return _result("error", f"{type(e).__name__}: {str(e)[:150]}")


# ---------------------------------------------------------------- reading replies
def _b64(data: str) -> str:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", errors="replace")


def _plain_part(part: dict) -> str | None:
    """Walk a (possibly multipart) payload and return the first text/plain body."""
    if part.get("mimeType") == "text/plain" and part.get("body", {}).get("data"):
        return _b64(part["body"]["data"])
    for sub in part.get("parts") or []:
        t = _plain_part(sub)
        if t is not None:
            return t
    return None


def strip_quotes(text: str) -> str:
    out = []
    for line in text.splitlines():
        if re.match(r"^\s*On .+wrote:\s*$", line):
            break
        if line.lstrip().startswith(">"):
            continue
        out.append(line)
    return "\n".join(out).strip()


def _header(msg: dict, name: str) -> str:
    for h in msg.get("payload", {}).get("headers", []):
        if h.get("name", "").lower() == name.lower():
            return h.get("value", "")
    return ""


async def list_replies(thread_ids: list[str], skip_ids: set[str] | None = None) -> list[dict]:
    """Messages in our threads that are replies. With skip_ids (the Gmail ids of the emails WE sent), only those are
    skipped, so a test where the same mailbox plays the vendor still works. Without it, skip anything from our address."""
    me = settings().gmail_sender.strip().lower()
    token = await _access_token()
    replies: list[dict] = []
    async with _client() as c:
        for tid in thread_ids:
            r = await c.get(f"{API}/threads/{tid}", params={"format": "full"}, headers={"Authorization": f"Bearer {token}"})
            if r.status_code != 200:
                log.warning("thread fetch failed (HTTP %s)", r.status_code)
                continue
            for m in r.json().get("messages", []):
                sender = _header(m, "From")
                if skip_ids is not None:
                    if m["id"] in skip_ids:
                        continue
                elif parseaddr(sender)[1].lower() == me:
                    continue
                text = strip_quotes(_plain_part(m.get("payload", {})) or m.get("snippet", ""))
                replies.append({"message_id": m["id"], "thread_id": m.get("threadId", tid), "from": sender,
                                "subject": _header(m, "Subject"), "date": _header(m, "Date"), "text": text})
    return replies


# ---------------------------------------------------------------- glue with the DB
async def _attachments(conn, refs: list) -> list[tuple[str, bytes, str]]:
    """Attachments are stored as references in the outbox and built at send time (never bytes in jsonb)."""
    out = []
    for ref in refs or []:
        if ref.get("kind") == "leveling_pdf":
            continue      # never email the bid comparison: it shows a vendor its competitors' prices (internal only)
        elif ref.get("kind") == "document" and ref.get("document_id"):
            d = await conn.fetchrow("SELECT filename, content FROM documents WHERE id=$1::uuid", ref["document_id"])
            if d:
                out.append((d["filename"], bytes(d["content"]), "application/pdf" if d["filename"].lower().endswith(".pdf") else "application/octet-stream"))
    return out


async def send_outbox_email(conn, payload: dict) -> dict:
    to = payload.get("to") or payload.get("email") or ""
    return await send_email(to, payload.get("subject") or "Question about your offer", payload.get("text", ""),
                            thread_id=payload.get("thread_id"), attachments=await _attachments(conn, payload.get("attach") or []))


async def poll_replies_once(conn) -> int:
    from app.db import ledger

    out_rows = await conn.fetch(
        """SELECT vendor_id, po_id, package_id, gmail_thread_id, max(at) last_at FROM vendor_messages
           WHERE direction='out' AND gmail_thread_id IS NOT NULL AND at > now() - interval '14 days'
           GROUP BY vendor_id, po_id, package_id, gmail_thread_id""")
    if not out_rows:
        return 0
    by_thread = {r["gmail_thread_id"]: r for r in out_rows}
    ours = {r["gmail_message_id"] for r in await conn.fetch(
        "SELECT gmail_message_id FROM vendor_messages WHERE direction='out' AND gmail_message_id IS NOT NULL AND gmail_thread_id = ANY($1::text[])",
        list(by_thread))}
    replies = await list_replies(list(by_thread), skip_ids=ours)
    hedge_model = None
    try:
        from app.models.runtime import models
        hedge_model = models().hedge
    except Exception:  # noqa: BLE001
        pass
    inserted = 0
    for rep in replies:
        o = by_thread.get(rep["thread_id"])
        if o is None or not rep["text"]:
            continue
        hedge = None
        if hedge_model is not None:
            try:
                hedge = hedge_model.score(rep["text"])["hedge"]
            except Exception:  # noqa: BLE001
                hedge = None
        new_id = await conn.fetchval(
            """INSERT INTO vendor_messages (vendor_id, po_id, package_id, direction, body, hedge, subject, to_email,
                                            gmail_message_id, gmail_thread_id, delivery, at)
               VALUES ($1,$2,$3,'in',$4,$5,$6,$7,$8,$9,'received', now())
               ON CONFLICT (gmail_message_id) WHERE gmail_message_id IS NOT NULL DO NOTHING RETURNING id""",
            o["vendor_id"], o["po_id"], o["package_id"], rep["text"], hedge, rep["subject"], settings().gmail_sender,
            rep["message_id"], rep["thread_id"])
        if new_id is None:
            continue
        inserted += 1
        await ledger.append(conn, actor_type="system", actor_id="gmail", event_type="email_received",
                            subject=str(new_id), payload={"vendor_id": str(o["vendor_id"]), "thread_id": rep["thread_id"]})
        if o["package_id"]:
            try:
                from app.harness.core import SYSTEM
                from app.jobs import runner
                jid = await runner.create_job(conn, template="read_reply",
                                              args={"package_id": str(o["package_id"]), "reply_text": rep["text"]},
                                              principal=SYSTEM, goal="Read vendor email reply")
                from app.agents.scheduler import record
                await record(conn, "auditor", "read_reply", "event", f"email from {rep['from'][:60]}",
                             "Vendor replied; reading it and updating the odds", [jid])
            except Exception:  # noqa: BLE001
                log.exception("could not create read_reply job")
    return inserted


async def gmail_poll_loop(stop: asyncio.Event) -> None:
    from app.db.pool import pool

    while not stop.is_set():
        if configured():
            try:
                async with pool().acquire() as c:
                    n = await poll_replies_once(c)
                    if n:
                        log.info("gmail: %d new repl%s", n, "y" if n == 1 else "ies")
            except Exception as e:  # noqa: BLE001
                log.error("gmail poll error: %s", type(e).__name__)
        try:
            await asyncio.wait_for(stop.wait(), timeout=60)
        except asyncio.TimeoutError:
            pass
