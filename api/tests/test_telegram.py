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
    counter = iter(range(1000, 100000))

    def handler(req: httpx.Request) -> httpx.Response:
        method = req.url.path.rsplit("/", 1)[-1]
        if req.headers.get("content-type", "").startswith("multipart"):
            body = req.content
            calls.append((method, {"multipart": True, "bytes": len(body), "caption": body.decode("utf-8", "ignore").split('name="caption"')[1][:300],
                                   "chat_id": int(body.decode("utf-8", "ignore").split('name="chat_id"')[1].split()[0])}))
            return httpx.Response(200, json={"ok": True, "result": {"message_id": next(counter)}})
        calls.append((method, json.loads(req.content)))
        if method == "getMe":
            res = {"username": "cc_bot"}
        elif method == "getFile":
            res = {"file_path": "voice/file_1.oga"}
        elif method == "sendMessage":
            res = {"message_id": next(counter)}
        else:
            res = True
        return httpx.Response(200, json={"ok": True, "result": res})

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
        await c.execute("DELETE FROM telegram_messages WHERE chat_id = ANY($1)", [CHAT, CHAT2])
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
    assert len(texts(sent)) == 1 and texts(sent)[0].endswith(telegram_bot.E(telegram_bot.LINK_FIRST))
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
        assert texts(sent)[0].endswith("Your role can't start that.")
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
    assert "<b>Waiting for you:" in texts(sent)[0]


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


# ================================================================== agents that act and reply
import asyncio
import base64


def reply_msg(chat, text, to_id):
    m = msg(chat, text)
    m["message"]["reply_to_message"] = {"message_id": to_id}
    return m


async def card_for(conn, chat, aid):
    """Send the approval card the way Herald does and return its Telegram message id."""
    assert (await tg.send_approval_card(conn, chat, aid))["ok"]
    return await conn.fetchval("SELECT message_id FROM telegram_messages WHERE chat_id=$1 AND kind='approval' AND ref=$2 "
                               "ORDER BY created_at DESC LIMIT 1", chat, str(aid))


def fake_llm(monkeypatch, text, calls=None):
    async def fake(**kw):
        if kw.get("task") == "telegram_intent":
            return {"text": "help", "fallback_used": True}
        if calls is not None:
            calls.append(kw)
        return {"text": text, "fallback_used": False}
    monkeypatch.setattr("app.llm.router.complete", fake)


@needs_db
@pytest.mark.asyncio
async def test_notify_has_agent_header(conn, sent):
    await link(conn, sent, CHAT, "buyer@countercheck.demo")
    await tg.notify(conn, "Busduct likely 11 days late", agent="tracker")
    assert texts(sent)[0].startswith("<b>🟠 Tracker</b>")
    sent.clear()
    assert await tg.agent_say(conn, "auditor", "New bid read: no cover-bid signs") >= 1
    assert texts(sent)[0].startswith("<b>🔵 Auditor</b>")
    sent.clear()
    await tg.agent_say(conn, "scout", "photo time", photo=b"\x89PNG")
    assert [m for m, _ in sent] == ["sendPhoto"] and "🟢 Scout" in sent[0][1]["caption"]


@needs_db
@pytest.mark.asyncio
async def test_approval_card_owner_agent_and_memory(conn, sent):
    await link(conn, sent, CHAT, "buyer@countercheck.demo")
    fid, aid = await make_approval(conn)
    try:
        mid = await card_for(conn, CHAT, aid)
        assert mid
        t = texts(sent)[-1]
        assert t.startswith("<b>🔵 Auditor · needs your approval</b>") and "Please confirm" in t
    finally:
        await drop_approval(conn, fid, aid)


@needs_db
@pytest.mark.asyncio
async def test_reply_revises_draft_and_resends(conn, sent, monkeypatch):
    await link(conn, sent, CHAT, "buyer@countercheck.demo")
    fid, aid = await make_approval(conn)
    await conn.execute("UPDATE approvals SET payload = payload || '{\"subject\": \"Delivery question\"}' WHERE id=$1", aid)
    llm_calls: list = []
    fake_llm(monkeypatch, "Hello Priya, I hope you are well.\n- Please confirm the delivery date.", llm_calls)
    try:
        mid = await card_for(conn, CHAT, aid)
        sent.clear()
        await telegram_bot.handle_update(conn, reply_msg(CHAT, "write it in bullet points, greet her and ask about her health, keep the subject the same", mid))
        pl = await conn.fetchval("SELECT payload FROM approvals WHERE id=$1", aid)
        assert "- Please confirm the delivery date." in pl["text"] and pl["text"].startswith("Hello Priya")
        assert pl["subject"] == "Delivery question"                       # not changed
        assert "never invent" in llm_calls[0]["messages"][0]["content"].lower()
        assert await conn.fetchval("SELECT count(*) FROM ledger_events WHERE event_type='draft_revised' AND subject=$1", str(aid)) == 1
        card = [p for m, p in sent if m == "sendMessage" and p.get("reply_markup")]
        assert card and card[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == f"ap:{aid}"
        assert "Hello Priya" in card[-1]["text"] and "needs your approval" in card[-1]["text"]
        assert await conn.fetchval("SELECT status FROM approvals WHERE id=$1", aid) == "pending"
    finally:
        await drop_approval(conn, fid, aid)


@needs_db
@pytest.mark.asyncio
async def test_subject_changes_only_when_asked(conn, sent, monkeypatch):
    await link(conn, sent, CHAT, "buyer@countercheck.demo")
    fid, aid = await make_approval(conn)
    await conn.execute("UPDATE approvals SET payload = payload || '{\"subject\": \"Old subject\"}' WHERE id=$1", aid)
    fake_llm(monkeypatch, "Please confirm the delivery date, thanks.")
    try:
        mid = await card_for(conn, CHAT, aid)
        await telegram_bot.handle_update(conn, reply_msg(CHAT, "make it friendlier, change the subject to Quick check on delivery", mid))
        pl = await conn.fetchval("SELECT payload FROM approvals WHERE id=$1", aid)
        assert pl["subject"] == "Quick check on delivery" and pl["text"] == "Please confirm the delivery date, thanks."
    finally:
        await drop_approval(conn, fid, aid)


@needs_db
@pytest.mark.asyncio
async def test_revision_that_invents_numbers_is_dropped(conn, sent, monkeypatch):
    await link(conn, sent, CHAT, "buyer@countercheck.demo")
    fid, aid = await make_approval(conn)
    fake_llm(monkeypatch, "Please confirm delivery by 15 March, 40 units.")
    try:
        mid = await card_for(conn, CHAT, aid)
        sent.clear()
        await telegram_bot.handle_update(conn, reply_msg(CHAT, "make it shorter", mid))
        assert (await conn.fetchval("SELECT payload FROM approvals WHERE id=$1", aid))["text"] == "Please confirm the delivery date."
        assert "unchanged" in texts(sent)[-1]
    finally:
        await drop_approval(conn, fid, aid)


@needs_db
@pytest.mark.asyncio
async def test_site_supervisor_cannot_revise(conn, sent, monkeypatch):
    await link(conn, sent, CHAT2, "site@countercheck.demo")
    fid, aid = await make_approval(conn)
    fake_llm(monkeypatch, "Hacked text")
    try:
        mid = await card_for(conn, CHAT2, aid)
        sent.clear()
        await telegram_bot.handle_update(conn, reply_msg(CHAT2, "write it in bullet points", mid))
        assert "can't edit" in texts(sent)[-1]
        assert (await conn.fetchval("SELECT payload FROM approvals WHERE id=$1", aid))["text"] == "Please confirm the delivery date."
    finally:
        await drop_approval(conn, fid, aid)


@needs_db
@pytest.mark.asyncio
async def test_reply_approve_and_reject(conn, sent):
    await link(conn, sent, CHAT, "buyer@countercheck.demo")
    fid, aid = await make_approval(conn)
    fid2, aid2 = await make_approval(conn)
    try:
        m1, m2 = await card_for(conn, CHAT, aid), await card_for(conn, CHAT, aid2)
        await telegram_bot.handle_update(conn, reply_msg(CHAT, "send it", m1))
        await telegram_bot.handle_update(conn, reply_msg(CHAT, "No", m2))
        assert await conn.fetchval("SELECT status FROM approvals WHERE id=$1", aid) == "approved"
        assert await conn.fetchval("SELECT status FROM approvals WHERE id=$1", aid2) == "rejected"
        assert await conn.fetchval("SELECT count(*) FROM outbox WHERE idempotency_key=$1", f"approval:{aid}") == 1
    finally:
        await drop_approval(conn, fid, aid)
        await drop_approval(conn, fid2, aid2)


async def finish_job(conn, job_id, result, png: bytes | None = None):
    step = await conn.fetchval("SELECT id FROM job_steps WHERE job_id=$1", job_id)
    await conn.execute("UPDATE job_steps SET status='done', output=$2 WHERE id=$1", step, {"result": result})
    await conn.execute("UPDATE jobs SET status='done' WHERE id=$1", job_id)
    if png:
        await conn.execute("INSERT INTO work_artifacts (job_id, kind, name, mime, content, expires_at) VALUES ($1,'chart','chart.png','image/png',$2, now() + interval '1 hour')",
                           job_id, {"png_base64": base64.b64encode(png).decode()})


async def run_ask(conn, sent, monkeypatch, text, result, png=None, reply_to=None):
    from app.skills import load_all  # noqa: F401  registers every skill
    fake_llm(monkeypatch, "help")
    monkeypatch.setattr(telegram_bot, "POLL_S", 0.05)
    before = {r["id"] for r in await conn.fetch("SELECT id FROM jobs")}
    u = msg(CHAT, text) if reply_to is None else reply_msg(CHAT, text, reply_to)
    await telegram_bot.handle_update(conn, u)
    job = await conn.fetchval("SELECT id FROM jobs WHERE goal LIKE 'Analysis:%' ORDER BY created_at DESC LIMIT 1")
    assert job not in before
    await finish_job(conn, job, result, png)
    await asyncio.gather(*telegram_bot._tasks)
    return job


@needs_db
@pytest.mark.asyncio
async def test_ask_sends_answer_table_and_photo(conn, sent, monkeypatch):
    await link(conn, sent, CHAT, "buyer@countercheck.demo")
    rows = [{"vendor": f"V{i}", "total": i * 1000} for i in range(12)]
    job = await run_ask(conn, sent, monkeypatch, "/ask chart of total price by vendor",
                        {"configured": True, "answer": "V0 is cheapest.", "table": rows}, png=b"\x89PNG-fake")
    assert any("Conductor is on it" in t for t in texts(sent))
    ans = [t for t in texts(sent) if "V0 is cheapest." in t][0]
    assert ans.startswith("<b>🟣 Conductor</b>") and "<pre>" in ans and "V7" in ans and "V8" not in ans and "4 more row(s)" in ans
    photo = [p for m, p in sent if m == "sendPhoto"]
    assert photo and photo[0]["multipart"] and photo[0]["bytes"] > 9
    assert await conn.fetchval("SELECT count(*) FROM telegram_messages WHERE chat_id=$1 AND kind='chart' AND ref=$2", CHAT, str(job)) == 2


@needs_db
@pytest.mark.asyncio
async def test_ask_when_sandbox_is_off(conn, sent, monkeypatch):
    await link(conn, sent, CHAT, "buyer@countercheck.demo")
    await run_ask(conn, sent, monkeypatch, "which vendor is cheapest", {"configured": False, "answer": None, "table": []})
    assert "E2B" in texts(sent)[-1] and not [m for m, _ in sent if m == "sendPhoto"]


@needs_db
@pytest.mark.asyncio
async def test_reply_to_chart_asks_on_same_dataset(conn, sent, monkeypatch):
    await link(conn, sent, CHAT, "buyer@countercheck.demo")
    await conn.execute("INSERT INTO telegram_messages (chat_id, message_id, kind, ref) VALUES ($1,555,'forecast','dataset:purchase_orders') ON CONFLICT DO NOTHING", CHAT)
    job = await run_ask(conn, sent, monkeypatch, "which of these is the biggest order?", {"configured": True, "answer": "ok", "table": []}, reply_to=555)
    inp = await conn.fetchval("SELECT input FROM job_steps WHERE job_id=$1", job)
    assert inp["dataset"] == "purchase_orders"
    await conn.execute("DELETE FROM telegram_messages WHERE chat_id=$1", CHAT)


@needs_db
@pytest.mark.asyncio
async def test_run_buyer_ok_site_refused(conn, sent, monkeypatch):
    seen = []

    async def fake_run(c, agent, task, reason, why=None):
        seen.append((agent, task, reason, why))
        return "Checked 3 order(s)"
    monkeypatch.setattr("app.agents.scheduler.run_task", fake_run)
    fake_llm(monkeypatch, "help")
    await link(conn, sent, CHAT, "buyer@countercheck.demo")
    await telegram_bot.handle_update(conn, msg(CHAT, "wake up the tracker"))
    assert seen == [("tracker", "watch_orders", "manual", "asked on Telegram by Kartik Buyer")]
    assert texts(sent)[-1].startswith("<b>🟠 Tracker</b>") and "Checked 3 order(s)" in texts(sent)[-1]
    await link(conn, sent, CHAT2, "site@countercheck.demo")
    await telegram_bot.handle_update(conn, msg(CHAT2, "/run auditor bid_sweep"))
    assert "Only a procurement manager" in texts(sent)[-1] and len(seen) == 1


@needs_db
@pytest.mark.asyncio
async def test_forecast_cartel_spec_read_latest_outputs(conn, sent, monkeypatch):
    from app.skills import load_all  # noqa: F401
    await link(conn, sent, CHAT, "buyer@countercheck.demo")
    jid = await conn.fetchval("INSERT INTO jobs (goal, status, principal) VALUES ('t','done','{}') RETURNING id")
    outs = {"tracker.lead_time": {"orders": [{"item": "Busduct", "short": "A", "p50": "2027-01-10", "p90": "2027-01-25", "p_late": 0.62}]},
            "auditor.cartel_lens": {"flagged": ["AB"], "pairs": [1], "claims": [{"text": "Bids A and B: independence not established (price, wording)"}]},
            "auditor.compliance": {"summary": {"A": {"complies": 5, "does_not_comply": 1, "excluded": 0, "not_stated": 2}}}}
    try:
        for i, (sk, res) in enumerate(outs.items()):
            await conn.execute("INSERT INTO job_steps (job_id, step_key, skill_id, status, output, finished_at) VALUES ($1,$2,$3,'done',$4, now() + make_interval(secs => 100))",
                               jid, f"x{i}", sk, {"result": res})
        for cmd, needle in (("/forecast", "62% late"), ("/cartel", "AB"), ("/spec", "5 comply, 1 don't")):
            sent.clear()
            await telegram_bot.handle_update(conn, msg(CHAT, cmd))
            assert needle in texts(sent)[-1], cmd
    finally:
        await conn.execute("DELETE FROM job_steps WHERE job_id=$1", jid)
        await conn.execute("DELETE FROM jobs WHERE id=$1", jid)


@needs_db
@pytest.mark.asyncio
async def test_pdf_sends_document(conn, sent, monkeypatch):
    from app.skills import load_all  # noqa: F401
    await link(conn, sent, CHAT, "buyer@countercheck.demo")
    jid = await conn.fetchval("INSERT INTO jobs (goal, status, principal) VALUES ('t','done','{}') RETURNING id")
    await conn.execute("INSERT INTO job_steps (job_id, step_key, skill_id, status, output, finished_at) VALUES ($1,'p','auditor.bid_leveling','done',$2, now() + make_interval(secs => 100))",
                       jid, {"result": {"vendors": {"A": "Vendor A"}, "totals": {"A": {"quoted": 100, "adjusted_range": [100, 120], "excluded_items": 1}}, "exclusions": []}})
    try:
        monkeypatch.setattr("app.integrations.reports.leveling_pdf", lambda r, **kw: b"%PDF-fake")
        await telegram_bot.handle_update(conn, msg(CHAT, "/pdf"))
        doc = [p for m, p in sent if m == "sendDocument"]
        assert doc and doc[0]["multipart"]
    finally:
        await conn.execute("DELETE FROM job_steps WHERE job_id=$1", jid)
        await conn.execute("DELETE FROM jobs WHERE id=$1", jid)


@needs_db
@pytest.mark.asyncio
async def test_unknown_text_gets_examples_not_menu(conn, sent, monkeypatch):
    fake_llm(monkeypatch, "banana")
    await link(conn, sent, CHAT, "buyer@countercheck.demo")
    await telegram_bot.handle_update(conn, msg(CHAT, "zzz qqq"))
    assert "I didn't get that" in texts(sent)[-1] and "What I can do" not in texts(sent)[-1]


def voice_update(chat):
    return {"update_id": 3, "message": {"chat": {"id": chat}, "voice": {"file_id": "F1", "mime_type": "audio/ogg"}, "from": {"username": "t"}}}


@needs_db
@pytest.mark.asyncio
async def test_voice_note_is_transcribed_and_handled(conn, sent, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    got = {}

    async def fake_tr(audio, mime):
        got["audio"] = audio
        return {"text": "what is waiting for me", "provider": "sarvam", "language": "en-IN"}
    monkeypatch.setattr("app.integrations.voice.transcribe", fake_tr)
    fake_llm(monkeypatch, "banana")

    # the audio download goes through the same mocked transport (GET of the file URL)
    def handler(req: httpx.Request) -> httpx.Response:
        if "/file/bot" in req.url.path:
            return httpx.Response(200, content=b"OGGDATA")
        method = req.url.path.rsplit("/", 1)[-1]
        sent.append((method, json.loads(req.content)))
        return httpx.Response(200, json={"ok": True, "result": {"file_path": "v/f.oga"} if method == "getFile" else {"message_id": 1}})
    monkeypatch.setattr(tg, "_client", lambda timeout=30: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    await link(conn, sent, CHAT, "buyer@countercheck.demo")
    await telegram_bot.handle_update(conn, voice_update(CHAT))
    assert got["audio"] == b"OGGDATA"
    ts = texts(sent)
    assert "🎙 heard: what is waiting for me" in ts[0] and "Waiting for you:" in ts[1]
    assert "SECRET-TOKEN" not in caplog.text


@needs_db
@pytest.mark.asyncio
async def test_voice_without_provider_says_so(conn, sent, monkeypatch):
    async def none(audio, mime):
        return {"text": "", "provider": None, "language": None}
    monkeypatch.setattr("app.integrations.voice.transcribe", none)
    monkeypatch.setattr(tg, "download_file", lambda fid: asyncio.sleep(0, result=b"x"))
    await link(conn, sent, CHAT, "buyer@countercheck.demo")
    await telegram_bot.handle_update(conn, voice_update(CHAT))
    assert "No speech service" in texts(sent)[-1]
