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


BID_PROMPT = ("This PDF is a supplier's bid or quotation. List every priced line item as JSON: "
              '{"lines": [{"description": str, "qty": number or null, "unit": str or null, "unit_price": number or null, '
              '"kind": "labour" or "equipment"}]}. unit_price is the price for ONE unit in rupees, null when the line says excluded, '
              "not quoted or by others. kind is labour for installation, laying, testing, supervision or other services. "
              "Use only what is printed. Return JSON only.")


async def pdf_bid_lines(data: bytes) -> dict:
    """Scanned or image-only bid PDFs: Gemini reads the pages directly. Returns {lines, model, error}. Never raises."""
    import json
    s = settings()
    if not s.gemini_api_key:
        return {"lines": [], "error": "GEMINI_API_KEY not set"}
    body = {"contents": [{"role": "user", "parts": [{"text": BID_PROMPT},
                                                    {"inlineData": {"mimeType": "application/pdf", "data": base64.b64encode(data).decode()}}]}],
            "generationConfig": {"maxOutputTokens": 6000, "temperature": 0.0, "responseMimeType": "application/json"}}
    if "flash" in s.gemini_model:
        body["generationConfig"]["thinkingConfig"] = {"thinkingBudget": 0}
    try:
        async with httpx.AsyncClient(timeout=90, transport=_transport) as client:
            r = await client.post(GEMINI_URL.format(model=s.gemini_model), headers={"x-goog-api-key": s.gemini_api_key}, json=body)
            r.raise_for_status()
            d = r.json()
        text = "".join(p.get("text", "") for p in d["candidates"][0].get("content", {}).get("parts", []))
        items = json.loads(strip_fences(text)).get("lines", [])
    except Exception as e:  # noqa: BLE001
        return {"lines": [], "model": s.gemini_model, "error": type(e).__name__}

    def num(v):
        try:
            return float(str(v).replace(",", "").replace("₹", "").strip()) if v not in (None, "") else None
        except ValueError:
            return None
    out = []
    for i, it in enumerate(items if isinstance(items, list) else []):
        desc = str(it.get("description") or "").strip()
        if desc:
            out.append({"code": f"L-{i + 1:02d}", "description": desc, "qty": num(it.get("qty")) or 1.0, "unit": str(it.get("unit") or "no"),
                        "unit_price": num(it.get("unit_price")), "page": None, "kind": "labour" if it.get("kind") == "labour" else "equipment"})
    return {"lines": out, "model": s.gemini_model, "error": None}


PAGE_PROMPT = ("This image is one page of a procurement document (bid, drawing, data sheet, delivery note or letter). "
               "{question}. Answer as JSON: "
               '{{"text": "two or three plain sentences on what this page shows", "facts": ["short fact with its number, unit, date or name", ...]}}. '
               "Use only what is printed or drawn on this page. If the page is blank or unreadable, say so in text and leave facts empty. "
               "Return JSON only.")


async def page_read(png: bytes, question: str) -> dict:
    """One page image -> {text, facts, provider, model, error}. Never raises. Gemini output is unverified."""
    import json
    s = settings()
    if not s.gemini_api_key:
        return {"text": "", "facts": [], "provider": None, "error": "GEMINI_API_KEY not set"}
    body = {"contents": [{"role": "user", "parts": [{"text": PAGE_PROMPT.format(question=question.strip().rstrip("."))},
                                                    {"inlineData": {"mimeType": mime_of(png), "data": base64.b64encode(png).decode()}}]}],
            "generationConfig": {"maxOutputTokens": 1500, "temperature": 0.1, "responseMimeType": "application/json"}}
    if "flash" in s.gemini_model:
        body["generationConfig"]["thinkingConfig"] = {"thinkingBudget": 0}
    try:
        async with httpx.AsyncClient(timeout=60, transport=_transport) as client:
            r = await client.post(GEMINI_URL.format(model=s.gemini_model), headers={"x-goog-api-key": s.gemini_api_key}, json=body)
            r.raise_for_status()
            d = r.json()
        text = "".join(p.get("text", "") for p in d["candidates"][0].get("content", {}).get("parts", []))
        obj = json.loads(strip_fences(text))
    except Exception as e:  # noqa: BLE001  type only, never request details
        return {"text": "", "facts": [], "provider": "gemini", "model": s.gemini_model, "error": type(e).__name__}
    facts = obj.get("facts") if isinstance(obj, dict) else None
    return {"text": str((obj or {}).get("text") or "").strip(), "facts": [str(f) for f in facts][:30] if isinstance(facts, list) else [],
            "provider": "gemini", "model": s.gemini_model, "error": None}
