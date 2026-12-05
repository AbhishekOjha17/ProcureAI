"""Bids that arrive by email. Gmail HTTP is mocked; the DB test skips without DATABASE_URL."""
import base64
import os
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio

from app.integrations import gmail

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="DATABASE_URL not set")
ME = "procure@example.com"


def test_pick_package_and_vendor():
    pk = [{"id": 1, "name": "LT Switchgear and Panels"}, {"id": 2, "name": "HT Cables"}]
    assert gmail.pick_package(pk, "Our bid for LT switchgear & panels, rev 1")["id"] == 1
    assert gmail.pick_package(pk, "hello") is None
    assert gmail.pick_package(pk[:1], "hello")["id"] == 1          # only one package: that one
    known = {"sales@shakti.in": "Shakti Electricals Pvt Ltd"}
    assert gmail.vendor_from_email("Ravi <sales@shakti.in>", "", known, ME) == ("Shakti Electricals Pvt Ltd", "sales@shakti.in")
    assert gmail.vendor_from_email(f"Me <{ME}>", "Hi\nVendor: Kota Power Ltd\nthanks", known, ME) == ("Kota Power Ltd", None)
    assert gmail.vendor_from_email("Asha <asha@gajraj-electricals.in>", "", known, ME) == ("Asha", "asha@gajraj-electricals.in")
    assert gmail.vendor_from_email("<bids@desert-grid.com>", "", known, ME)[0] == "Desert Grid"


def test_pdf_parts_found_in_nested_payload():
    payload = {"parts": [{"mimeType": "text/plain", "body": {"data": "eA"}},
                         {"parts": [{"filename": "Bid.PDF", "body": {"attachmentId": "a1"}}, {"filename": "logo.png", "body": {"attachmentId": "a2"}}]}]}
    assert [p["attachment_id"] for p in gmail._pdf_parts(payload)] == ["a1"]


@pytest_asyncio.fixture
async def db():
    from app.db import pool as poolmod
    poolmod._pool = None
    await poolmod.open_pool()
    from seed import load
    await load.main()
    async with poolmod.pool().acquire() as c:
        yield c
    await poolmod.pool().close()
    poolmod._pool = None


@needs_db
async def test_bid_email_is_ingested_once(db, monkeypatch):
    c = db
    pdf = bytes(await c.fetchval("""SELECT d.content FROM documents d JOIN bids b ON b.document_id=d.id JOIN vendors v ON v.id=b.vendor_id
                                    WHERE v.short='A'"""))
    s = SimpleNamespace(gmail_client_id="id", gmail_client_secret="sec", gmail_refresh_token="rt", gmail_sender=ME, bid_inbox=True)
    monkeypatch.setattr(gmail, "settings", lambda: s)
    gmail._token.update({"value": None, "expires": 0.0})
    b64 = lambda b: base64.urlsafe_b64encode(b).decode()  # noqa: E731
    text = "Dear team,\nVendor: Kota Power Ltd\nPlease find our bid for LT Switchgear and Panels attached."

    def handler(req: httpx.Request):
        u = str(req.url)
        if "oauth2" in u:
            return httpx.Response(200, json={"access_token": "t", "expires_in": 3600})
        if u.endswith("/attachments/att1"):
            return httpx.Response(200, json={"data": b64(pdf)})
        if "/messages/m1" in u:
            return httpx.Response(200, json={"id": "m1", "threadId": "t1", "payload": {
                "headers": [{"name": "From", "value": f"Me <{ME}>"}, {"name": "Subject", "value": "Bid: LT Switchgear and Panels"}],
                "parts": [{"mimeType": "text/plain", "body": {"data": b64(text.encode())}},
                          {"filename": "kota_bid.pdf", "mimeType": "application/pdf", "body": {"attachmentId": "att1"}}]}})
        if "/messages" in u:
            assert "filename:pdf" in req.url.params["q"]
            return httpx.Response(200, json={"messages": [{"id": "m1"}]})
        return httpx.Response(404)
    monkeypatch.setattr(gmail, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    said = []

    async def fake_say(conn, agent, text, **kw):
        said.append((agent, text))
        return 1
    import app.agents.scheduler as sched
    monkeypatch.setattr(sched, "say", fake_say)

    assert await gmail.poll_bids_once(c) == 1
    row = await c.fetchrow("SELECT status, bid_id FROM email_intake WHERE gmail_message_id='m1'")
    assert row["status"] == "ingested"
    vendor = await c.fetchval("SELECT v.name FROM bids b JOIN vendors v ON v.id=b.vendor_id WHERE b.id=$1", row["bid_id"])
    assert vendor == "Kota Power Ltd"
    assert said and said[0][0] == "auditor" and "New bid by email: Kota Power Ltd" in said[0][1]
    assert 'by email' in (await c.fetchval("SELECT last_status FROM agent_schedules WHERE agent='auditor' AND task='bid_sweep'") or '')
    assert await gmail.poll_bids_once(c) == 0          # the same message is never handled twice


async def test_vision_reads_scanned_bid(monkeypatch):
    import json
    from app.docs import vision
    monkeypatch.setattr(vision, "settings", lambda: SimpleNamespace(gemini_api_key="k", gemini_model="gemini-2.5-flash"))
    seen = {}

    def handler(req):
        body = json.loads(req.content)
        seen["mime"] = body["contents"][0]["parts"][1]["inlineData"]["mimeType"]
        out = {"lines": [{"description": "ACB 4000A 4P", "qty": "1", "unit": "no", "unit_price": "18,30,000", "kind": "equipment"},
                         {"description": "Testing and commissioning", "qty": 1, "unit": "lot", "unit_price": None, "kind": "labour"}]}
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps(out)}]}}]})
    monkeypatch.setattr(vision, "_transport", httpx.MockTransport(handler))
    r = await vision.pdf_bid_lines(b"%PDF-1.4 scanned")
    assert seen["mime"] == "application/pdf" and r["error"] is None
    assert r["lines"][0]["unit_price"] == 1830000.0 and r["lines"][1]["unit_price"] is None and r["lines"][1]["kind"] == "labour"
