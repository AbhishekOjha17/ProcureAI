"""Read a diagram image with Gemini (vision) and get Mermaid text back. The result is never verified: say so."""
from __future__ import annotations

import base64
import re

import httpx

from app.config import settings

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
PROMPT = ("This image is a technical diagram (for example an electrical single-line diagram or a flowchart). "
          "Redraw it as Mermaid text: a `flowchart TD` with one node per box (use the text printed in the box as the label) "
          "and one edge per arrow or line (put any text on a line as the edge label). "
          "Use ONLY what is visible in the image. Do not add boxes, ratings or links that are not drawn. "
          "Return Mermaid text only, no explanation.")

_transport: httpx.AsyncBaseTransport | None = None     # tests put an httpx.MockTransport here


def configured() -> bool:
    return bool(settings().gemini_api_key)


def mime_of(data: bytes) -> str:
    return "image/png" if data[:4] == b"\x89PNG" else "image/jpeg"


def strip_fences(text: str) -> str:
    t = text.strip()
    m = re.search(r"```(?:mermaid)?\s*\n(.*?)```", t, re.S)
    return (m.group(1) if m else t).strip()


async def image_to_mermaid(data: bytes) -> dict:
    """Returns {configured, mermaid, provider, model, error}. Never raises for API problems."""
    s = settings()
    if not s.gemini_api_key:
        return {"configured": False, "mermaid": None, "error": "GEMINI_API_KEY not set"}
    body = {"contents": [{"role": "user", "parts": [{"text": PROMPT},
                                                    {"inlineData": {"mimeType": mime_of(data), "data": base64.b64encode(data).decode()}}]}],
            "generationConfig": {"maxOutputTokens": 2000, "temperature": 0.1}}
    if "flash" in s.gemini_model:
        body["generationConfig"]["thinkingConfig"] = {"thinkingBudget": 0}
    try:
        async with httpx.AsyncClient(timeout=30, transport=_transport) as client:
            r = await client.post(GEMINI_URL.format(model=s.gemini_model), headers={"x-goog-api-key": s.gemini_api_key}, json=body)
            r.raise_for_status()
            d = r.json()
        text = "".join(p.get("text", "") for p in d["candidates"][0].get("content", {}).get("parts", []))
    except Exception as e:  # noqa: BLE001  report the type only, never request details
        return {"configured": True, "mermaid": None, "provider": "gemini", "model": s.gemini_model, "error": type(e).__name__}
    text = strip_fences(text)
    if not text:
        return {"configured": True, "mermaid": None, "provider": "gemini", "model": s.gemini_model, "error": "empty answer"}
    return {"configured": True, "mermaid": text, "provider": "gemini", "model": s.gemini_model, "error": None}
