"""Speech to text for Telegram voice notes: Sarvam first, then Deepgram. Keys are never logged."""
from __future__ import annotations

import logging

import httpx

from app.config import settings

log = logging.getLogger("voice")
logging.getLogger("httpx").setLevel(logging.WARNING)


def _client(timeout: float = 60) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=timeout)


def _key(name: str) -> str:
    return getattr(settings(), name, "") or ""


async def _sarvam(audio: bytes, mime: str) -> dict | None:
    async with _client() as c:
        r = await c.post("https://api.sarvam.ai/speech-to-text", headers={"api-subscription-key": _key("sarvam_api_key")},
                         data={"model": "saaras:v4", "language_code": "unknown"}, files={"file": ("voice.ogg", audio, mime)})
    if r.status_code != 200:
        log.warning("sarvam stt failed: HTTP %s", r.status_code)
        return None
    j = r.json()
    return {"text": (j.get("transcript") or "").strip(), "provider": "sarvam", "language": j.get("language_code")}


async def _deepgram(audio: bytes, mime: str) -> dict | None:
    url = "https://api.deepgram.com/v1/listen?model=nova-3&smart_format=true&detect_language=true"
    async with _client() as c:
        r = await c.post(url, headers={"Authorization": f"Token {_key('deepgram_api_key')}", "Content-Type": mime}, content=audio)
    if r.status_code != 200:
        log.warning("deepgram stt failed: HTTP %s", r.status_code)
        return None
    ch = (r.json().get("results", {}).get("channels") or [{}])[0]
    alt = (ch.get("alternatives") or [{}])[0]
    return {"text": (alt.get("transcript") or "").strip(), "provider": "deepgram", "language": ch.get("detected_language")}


async def transcribe(audio: bytes, mime: str = "audio/ogg") -> dict:
    """Returns {text, provider, language}. No provider configured (or all failed) -> text '' and provider None."""
    for name, key, fn in (("sarvam", "sarvam_api_key", _sarvam), ("deepgram", "deepgram_api_key", _deepgram)):
        if not _key(key):
            continue
        try:
            res = await fn(audio, mime)
            if res and res["text"]:
                return res
        except Exception as e:
            log.warning("%s stt failed: %s", name, type(e).__name__)
    return {"text": "", "provider": None, "language": None}
