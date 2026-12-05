"""Telegram bot tests. All HTTP is mocked; DB tests need DATABASE_URL and `python -m seed.load` done first."""
import json
import logging
import os
import uuid
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio

from app.agents import telegram_bot
from app.integrations import telegram as tg

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="DATABASE_URL not set")
TOKEN = "123456:SECRET-TOKEN-VALUE"
CHAT = 900000001
CHAT2 = 900000002


@pytest.fixture
def sent(monkeypatch):
    """Mock Telegram: records every (method, params)."""
    calls: list[tuple[str, dict]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        method = req.url.path.rsplit("/", 1)[-1]
        calls.append((method, json.loads(req.content)))
        return httpx.Response(200, json={"ok": True, "result": {"username": "cc_bot"} if method == "getMe" else True})

    monkeypatch.setattr(tg, "settings", lambda: SimpleNamespace(telegram_bot_token=TOKEN))
    monkeypatch.setattr(tg, "_client", lambda timeout=30: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    return calls


def texts(calls):
    return [p["text"] for m, p in calls if m == "sendMessage"]


@pytest_asyncio.fixture
async def conn():
    from app.db import pool as dbpool
    from app.db.pool import close_pool, open_pool
    dbpool._pool = None            # drop any pool left over from another test's (closed) event loop
    pl = await open_pool()
    async with pl.acquire() as c:
        yield c
    await close_pool()


async def user_id(conn, email):
    return await conn.fetchval("SELECT id FROM users WHERE email=$1", email)


@pytest_asyncio.fixture(autouse=True)
async def cleanup():
    yield
    if os.environ.get("DATABASE_URL"):
        import asyncpg
        c = await asyncpg.connect(os.environ["DATABASE_URL"])
        await c.execute("DELETE FROM telegram_links WHERE chat_id = ANY($1)", [CHAT, CHAT2])
        await c.execute("DELETE FROM telegram_link_codes WHERE code LIKE 'TST%'")
        await c.close()


def msg(chat, text):
    return {"update_id": 1, "message": {"chat": {"id": chat}, "text": text, "from": {"username": "tester"}}}


async def link(conn, sent, chat, email):
    code = await tg.new_link_code(conn, await user_id(conn, email))
    await telegram_bot.handle_update(conn, msg(chat, f"/start {code}"))
    sent.clear()


async def make_approval(conn):
    fid = await conn.fetchval("INSERT INTO findings (skill_id, kind, title, status) VALUES ('auditor.one_question','question','Test finding','open') RETURNING id")
    aid = await conn.fetchval("INSERT INTO approvals (finding_id, action, payload, status) VALUES ($1,'send_question',$2,'pending') RETURNING id",
                              fid, {"to": "Vendor A", "text": "Please confirm the delivery date."})
    return fid, aid


async def drop_approval(conn, fid, aid):
    await conn.execute("DELETE FROM outbox WHERE idempotency_key=$1", f"approval:{aid}")
    await conn.execute("DELETE FROM approvals WHERE id=$1", aid)
    await conn.execute("DELETE FROM findings WHERE id=$1", fid)


def test_code_alphabet_has_no_confusing_chars():
    assert not set("01OI") & set(tg.ALPHABET)


@pytest.mark.asyncio
async def test_no_token_is_a_noop(monkeypatch):
    monkeypatch.setattr(tg, "settings", lambda: SimpleNamespace())
    assert not tg.configured()
    assert (await tg.api("getMe"))["ok"] is False
    import asyncio
    await tg.telegram_loop(asyncio.Event())      # returns at once


@needs_db
@pytest.mark.asyncio
async def test_link_flow(conn, sent):
    uid = await user_id(conn, "buyer@countercheck.demo")
    code = await tg.new_link_code(conn, uid)
    assert len(code) == 6 and not set("01OI") & set(code)
    code2 = await tg.new_link_code(conn, uid)                     # one live code per user
    assert await conn.fetchval("SELECT count(*) FROM telegram_link_codes WHERE user_id=$1", uid) == 1
    await telegram_bot.handle_update(conn, msg(CHAT, f"/start {code2}"))
    assert "Linked as Kartik Buyer (Procurement manager)" in texts(sent)[-1]
    assert await conn.fetchval("SELECT user_id FROM telegram_links WHERE chat_id=$1", CHAT) == uid
    assert await conn.fetchval("SELECT count(*) FROM telegram_link_codes WHERE code=$1", code2) == 0
    await telegram_bot.handle_update(conn, msg(CHAT, "/stop"))
    assert await conn.fetchval("SELECT count(*) FROM telegram_links WHERE chat_id=$1", CHAT) == 0


@needs_db
@pytest.mark.asyncio
async def test_unlinked_bad_and_expired_codes(conn, sent):
    await telegram_bot.handle_update(conn, msg(CHAT, "hello"))
    assert texts(sent) == [telegram_bot.E(telegram_bot.LINK_FIRST)]
    sent.clear()
    await telegram_bot.handle_update(conn, msg(CHAT, "/start ZZZZZZ"))
    assert "wrong or expired" in texts(sent)[0]
    uid = await user_id(conn, "buyer@countercheck.demo")
    await conn.execute("INSERT INTO telegram_link_codes (code, user_id, expires_at) VALUES ('TSTOLD',$1, now() - interval '1 minute')", uid)
    sent.clear()
    await telegram_bot.handle_update(conn, msg(CHAT, "/start TSTOLD"))
    assert "wrong or expired" in texts(sent)[0]
    assert await conn.fetchval("SELECT count(*) FROM telegram_links WHERE chat_id=$1", CHAT) == 0


@needs_db
@pytest.mark.asyncio
async def test_today_shows_pending_with_buttons(conn, sent):
    await link(conn, sent, CHAT, "buyer@countercheck.demo")
    fid, aid = await make_approval(conn)
    try:
        await telegram_bot.handle_update(conn, msg(CHAT, "/today"))
        mine = [p for m, p in sent if m == "sendMessage" and p.get("reply_markup")
                and p["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == f"ap:{aid}"]
        assert mine, "approval message with buttons missing"
        row = mine[0]["reply_markup"]["inline_keyboard"][0]
        assert row[1]["callback_data"] == f"rj:{aid}"
        assert "Please confirm the delivery date." in mine[0]["text"]
    finally:
        await drop_approval(conn, fid, aid)


def tap(chat, data, text="Original"):
    return {"update_id": 2, "callback_query": {"id": "cb1", "data": data,
                                               "message": {"message_id": 7, "text": text, "chat": {"id": chat}}}}


@needs_db
@pytest.mark.asyncio
async def test_buyer_approves_and_outbox_row(conn, sent):
    await link(conn, sent, CHAT, "buyer@countercheck.demo")
    fid, aid = await make_approval(conn)
    try:
        await telegram_bot.handle_update(conn, tap(CHAT, f"ap:{aid}"))
        assert await conn.fetchval("SELECT status FROM approvals WHERE id=$1", aid) == "approved"
        assert await conn.fetchval("SELECT count(*) FROM outbox WHERE idempotency_key=$1", f"approval:{aid}") == 1
        edit = [p for m, p in sent if m == "editMessageText"][0]
        assert "Approved by Kartik Buyer" in edit["text"] and edit["reply_markup"] == {"inline_keyboard": []}
        sent.clear()
        await telegram_bot.handle_update(conn, tap(CHAT, f"ap:{aid}"))          # second tap
        assert [p["text"] for m, p in sent if m == "answerCallbackQuery"] == ["Already decided"]
    finally:
        await drop_approval(conn, fid, aid)


@needs_db
@pytest.mark.asyncio
async def test_site_supervisor_cannot_approve(conn, sent):
    await link(conn, sent, CHAT2, "site@countercheck.demo")
    fid, aid = await make_approval(conn)
    try:
        await telegram_bot.handle_update(conn, tap(CHAT2, f"ap:{aid}"))
        assert "can't approve" in [p["text"] for m, p in sent if m == "answerCallbackQuery"][0]
        assert await conn.fetchval("SELECT status FROM approvals WHERE id=$1", aid) == "pending"
        # and the site supervisor cannot start an audit
        sent.clear()
        await telegram_bot.handle_update(conn, msg(CHAT2, "/check"))
        assert texts(sent) == ["Your role can't start that."]
    finally:
        await drop_approval(conn, fid, aid)


@needs_db
@pytest.mark.asyncio
async def test_free_text_garbage_llm_falls_back_to_keywords(conn, sent, monkeypatch):
    async def garbage(**kw):
        return {"text": "banana ??? 42", "fallback_used": False}
    monkeypatch.setattr("app.llm.router.complete", garbage)
    await link(conn, sent, CHAT, "buyer@countercheck.demo")
    await telegram_bot.handle_update(conn, msg(CHAT, "what is waiting for me"))
    assert texts(sent)[0].startswith("<b>Waiting for you:")


@needs_db
@pytest.mark.asyncio
async def test_orders_and_agents_replies(conn, sent):
    await link(conn, sent, CHAT, "buyer@countercheck.demo")
    await telegram_bot.handle_update(conn, msg(CHAT, "/orders"))
    assert "open order" in texts(sent)[0]
    sent.clear()
    await telegram_bot.handle_update(conn, msg(CHAT, "/agents"))
    assert texts(sent)           # either the schedule list or "not scheduled yet"


@needs_db
@pytest.mark.asyncio
async def test_notify_reaches_linked_chat_only_for_role(conn, sent):
    await link(conn, sent, CHAT, "buyer@countercheck.demo")
    assert await tg.notify(conn, "Tracker: busduct will slip") >= 1
    sent.clear()
    assert await tg.notify(conn, "x", roles=["Site supervisor"]) == 0
    assert not texts(sent)


@needs_db
@pytest.mark.asyncio
async def test_token_never_logged(conn, sent, caplog, monkeypatch):
    caplog.set_level(logging.DEBUG)
    def boom(timeout=30):
        raise httpx.ConnectError("failed for https://api.telegram.org/bot" + TOKEN)
    await link(conn, sent, CHAT, "buyer@countercheck.demo")
    await telegram_bot.handle_update(conn, msg(CHAT, "/help"))
    monkeypatch.setattr(tg, "_client", boom)
    assert (await tg.api("sendMessage", chat_id=1, text="x"))["ok"] is False
    assert await tg.notify(conn, "hello") == 0
    assert "SECRET-TOKEN" not in caplog.text
    assert "SECRET-TOKEN" not in json.dumps(await tg.api("getMe"))
