"""Gmail integration tests. All HTTP is mocked; DB tests skip without DATABASE_URL."""
import base64
import email
import json
import os
import uuid
from types import SimpleNamespace

import httpx
import pytest

from app.integrations import gmail

SENDER = "buyer@example.com"


def b64(s: str) -> str:
    return base64.urlsafe_b64encode(s.encode()).decode()


@pytest.fixture
def cfg(monkeypatch):
    s = SimpleNamespace(gmail_client_id="id", gmail_client_secret="sec", gmail_refresh_token="rt", gmail_sender=SENDER,
                        allowed_recipients=lambda: {"vendor@example.com"})
    monkeypatch.setattr(gmail, "settings", lambda: s)
    gmail._token.update({"value": None, "expires": 0.0})
    return s


def mock_http(monkeypatch, handler):
    monkeypatch.setattr(gmail, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))


@pytest.mark.asyncio
async def test_allow_list_blocks(cfg, monkeypatch):
    def boom(req):
        raise AssertionError("no HTTP call expected")
    mock_http(monkeypatch, boom)
    r = await gmail.send_email("stranger@example.com", "Hi", "text")
    assert r["status"] == "blocked"
    cfg.allowed_recipients = lambda: set()   # empty list blocks everything
    assert (await gmail.send_email("vendor@example.com", "Hi", "text"))["status"] == "blocked"


@pytest.mark.asyncio
async def test_not_configured(cfg, monkeypatch):
    cfg.gmail_refresh_token = ""
    assert not gmail.configured()
    r = await gmail.send_email("vendor@example.com", "Hi", "text")
    assert r["status"] == "not_configured"


@pytest.mark.asyncio
async def test_send_builds_correct_message(cfg, monkeypatch):
    seen = {}

    def handler(req: httpx.Request):
        if req.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        seen["auth"] = req.headers["authorization"]
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, json={"id": "m1", "threadId": "t1"})
    mock_http(monkeypatch, handler)
    r = await gmail.send_email("Vendor@Example.com", "Delivery date", "Please confirm.", thread_id="t0", in_reply_to="<abc@x>")
    assert r == {"status": "sent", "message_id": "m1", "thread_id": "t1", "reason": None}
    assert seen["auth"] == "Bearer tok" and seen["body"]["threadId"] == "t0"
    msg = email.message_from_bytes(base64.urlsafe_b64decode(seen["body"]["raw"]))
    assert msg["To"] == "Vendor@Example.com" and msg["Subject"] == "Delivery date" and msg["From"] == SENDER
    assert msg["In-Reply-To"] == "<abc@x>"
    parts = {p.get_content_type(): p for p in msg.walk()}
    assert parts["text/plain"].get_payload(decode=True).decode().startswith("Please confirm.")
    html = parts["text/html"].get_payload(decode=True).decode()
    assert "IIIT Kota" in html and "Please confirm." in html          # banner + address on every email


def thread_json(tid="t1"):
    quoted = "Yes, we can ship on 12 Dec.\n\n> earlier quoted line\nOn Mon, 1 Dec 2026, Buyer <buyer@example.com> wrote:\nold stuff"
    return {"messages": [
        {"id": "m1", "threadId": tid, "payload": {"mimeType": "text/plain", "headers": [{"name": "From", "value": f"Buyer <{SENDER}>"}],
                                                  "body": {"data": b64("our question")}}},
        {"id": "m2", "threadId": tid, "payload": {"mimeType": "multipart/alternative", "headers": [
            {"name": "From", "value": "Vendor <vendor@example.com>"}, {"name": "Subject", "value": "Re: Delivery"},
            {"name": "Date", "value": "Tue, 2 Dec 2026 10:00:00 +0530"}],
            "parts": [{"mimeType": "text/plain", "body": {"data": b64(quoted)}},
                      {"mimeType": "text/html", "body": {"data": b64("<p>html</p>")}}]}}]}


def gmail_handler(req: httpx.Request):
    if req.url.host == "oauth2.googleapis.com":
        return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
    return httpx.Response(200, json=thread_json())


@pytest.mark.asyncio
async def test_list_replies_strips_quotes(cfg, monkeypatch):
    mock_http(monkeypatch, gmail_handler)
    reps = await gmail.list_replies(["t1"])
    assert len(reps) == 1                      # our own message is skipped
    assert reps[0]["message_id"] == "m2" and reps[0]["subject"] == "Re: Delivery"
    assert reps[0]["text"] == "Yes, we can ship on 12 Dec."


@pytest.mark.asyncio
async def test_same_mailbox_reply_is_read(cfg, monkeypatch):
    """Demo with one Gmail account: the 'vendor' reply comes FROM our own address. Only the email we sent is skipped."""
    def handler(req: httpx.Request):
        if req.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        t = thread_json()
        t["messages"][1]["payload"]["headers"][0]["value"] = f"Work <{SENDER}>"     # reply sent from our own mailbox
        return httpx.Response(200, json=t)
    mock_http(monkeypatch, handler)
    reps = await gmail.list_replies(["t1"], skip_ids={"m1"})
    assert [r["message_id"] for r in reps] == ["m2"]
    assert await gmail.list_replies(["t1"]) == []          # old rule (by address) would have missed it


@pytest.mark.asyncio
async def test_poll_inserts_once(cfg, monkeypatch):
    if not os.environ.get("DATABASE_URL"):
        pytest.skip("DATABASE_URL not set")
    import asyncpg
    from app.jobs import runner
    mock_http(monkeypatch, gmail_handler)
    conn = await asyncpg.connect(os.environ["DATABASE_URL"])
    await conn.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")
    try:
        vid = await conn.fetchval("SELECT id FROM vendors LIMIT 1")
        if vid is None:
            pytest.skip("no seed data (run python -m seed.load)")
        tid = "test-thread-" + uuid.uuid4().hex[:8]
        await conn.execute("DELETE FROM vendor_messages WHERE gmail_message_id='m2'")
        await conn.execute("INSERT INTO vendor_messages (vendor_id, direction, body, gmail_thread_id, delivery) VALUES ($1,'out','q',$2,'sent')", vid, tid)
        monkeypatch.setattr(gmail, "list_replies", lambda ids, **kw: _fake(ids, tid))
        assert await gmail.poll_replies_once(conn) == 1
        assert await gmail.poll_replies_once(conn) == 0     # deduped
        row = await conn.fetchrow("SELECT * FROM vendor_messages WHERE gmail_message_id='m2'")
        assert row["direction"] == "in" and row["delivery"] == "received" and row["body"].startswith("Yes, we can")
        assert row["vendor_id"] == vid
    finally:
        await conn.execute("DELETE FROM vendor_messages WHERE gmail_message_id='m2' OR gmail_thread_id LIKE 'test-thread-%'")
        await conn.close()


async def _fake(ids, tid):
    assert tid in ids
    return [{"message_id": "m2", "thread_id": tid, "from": "v@example.com", "subject": "Re: Delivery", "date": "",
             "text": "Yes, we can ship on 12 Dec."}]


@pytest.mark.asyncio
async def test_send_with_attachment(cfg, monkeypatch):
    seen = {}

    def handler(req: httpx.Request):
        if req.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, json={"id": "m9", "threadId": "t9"})
    mock_http(monkeypatch, handler)
    r = await gmail.send_email("vendor@example.com", "Spec", "See the spec.", attachments=[("spec.pdf", b"%PDF-1.4 x", "application/pdf")])
    assert r["status"] == "sent"
    msg = email.message_from_bytes(base64.urlsafe_b64decode(seen["body"]["raw"]))
    att = [p for p in msg.walk() if p.get_filename()]
    assert att and att[0].get_filename() == "spec.pdf" and att[0].get_payload(decode=True).startswith(b"%PDF")
