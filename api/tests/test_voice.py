"""Speech-to-text providers, all HTTP mocked."""
import json
import logging
from types import SimpleNamespace

import httpx
import pytest

from app.integrations import voice


def setup(monkeypatch, handler, **keys):
    monkeypatch.setattr(voice, "settings", lambda: SimpleNamespace(**keys))
    monkeypatch.setattr(voice, "_client", lambda timeout=60: httpx.AsyncClient(transport=httpx.MockTransport(handler)))


@pytest.mark.asyncio
async def test_sarvam_first(monkeypatch):
    seen = []

    def h(req):
        seen.append((str(req.url), req.headers.get("api-subscription-key")))
        return httpx.Response(200, json={"transcript": "show me the chart", "language_code": "en-IN"})
    setup(monkeypatch, h, sarvam_api_key="SK-SECRET", deepgram_api_key="DG-SECRET")
    r = await voice.transcribe(b"audio", "audio/ogg")
    assert r == {"text": "show me the chart", "provider": "sarvam", "language": "en-IN"}
    assert seen == [("https://api.sarvam.ai/speech-to-text", "SK-SECRET")]


@pytest.mark.asyncio
async def test_falls_back_to_deepgram(monkeypatch):
    def h(req):
        if "sarvam" in req.url.host:
            return httpx.Response(500, json={})
        assert req.headers["authorization"] == "Token DG-SECRET" and req.headers["content-type"] == "audio/ogg"
        assert "model=nova-3" in str(req.url) and req.content == b"audio"
        return httpx.Response(200, json={"results": {"channels": [{"detected_language": "hi",
                                                                   "alternatives": [{"transcript": "namaste"}]}]}})
    setup(monkeypatch, h, sarvam_api_key="SK-SECRET", deepgram_api_key="DG-SECRET")
    r = await voice.transcribe(b"audio", "audio/ogg")
    assert r["text"] == "namaste" and r["provider"] == "deepgram" and r["language"] == "hi"


@pytest.mark.asyncio
async def test_none_configured_and_no_key_in_logs(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    setup(monkeypatch, lambda r: httpx.Response(200, json={}))
    assert await voice.transcribe(b"x", "audio/ogg") == {"text": "", "provider": None, "language": None}

    def boom(req):
        raise httpx.ConnectError("failed with key SK-SECRET")
    setup(monkeypatch, boom, sarvam_api_key="SK-SECRET")
    assert (await voice.transcribe(b"x", "audio/ogg"))["provider"] is None
    assert "SK-SECRET" not in caplog.text
