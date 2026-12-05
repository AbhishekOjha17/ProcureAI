"""LLM router: mask -> cache -> Groq main -> Groq small -> Gemini -> replay.  Logs every call to llm_calls.

The LLM only does language work. Callers must always pass a `fallback` text so the product still works
(with a visible flag) when every provider is down or out of quota.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from typing import Any

import asyncpg
import httpx

from app.config import settings

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

MASKS = [("EMAIL", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")),
         ("PHONE", re.compile(r"\+?\d[\d\s-]{8,}\d")),
         ("AMOUNT", re.compile(r"(?:INR|Rs\.?|₹)\s?[\d,]+(?:\.\d+)?", re.I))]


def mask(text: str) -> tuple[str, dict[str, str]]:
    table: dict[str, str] = {}
    for label, rx in MASKS:
        def sub(m, label=label):
            key = f"[{label}_{len([k for k in table if k.startswith('[' + label)]) + 1}]"
            table[key] = m.group(0)
            return key
        text = rx.sub(sub, text)
    return text, table


def unmask(text: str, table: dict[str, str]) -> str:
    for k, v in table.items():
        text = text.replace(k, v)
    return text


class _Bucket:
    """Per-model tokens-per-minute guard (Groq free plan: 8,000 TPM)."""
    def __init__(self, per_minute: int):
        self.cap, self.used, self.window = per_minute, 0, time.monotonic()

    def take(self, n: int) -> bool:
        now = time.monotonic()
        if now - self.window > 60:
            self.used, self.window = 0, now
        if self.used + n > self.cap:
            return False
        self.used += n
        return True


_buckets: dict[str, _Bucket] = {}


def _bucket(model: str) -> _Bucket:
    return _buckets.setdefault(model, _Bucket(7_500))


async def _groq(model: str, messages: list[dict], max_tokens: int, client: httpx.AsyncClient) -> dict:
    s = settings()
    if not s.groq_api_key:
        raise RuntimeError("no GROQ_API_KEY")
    # gpt-oss models "think" first and the thinking counts against the token limit:
    # keep thinking short and give it its own headroom, or the answer comes back empty.
    reasoning = "gpt-oss" in model
    limit = max_tokens + (800 if reasoning else 0)
    est = sum(len(m["content"]) for m in messages) // 3 + limit
    if not _bucket(model).take(est):
        raise RuntimeError("local tokens-per-minute guard")
    r = await client.post(GROQ_URL, headers={"Authorization": f"Bearer {s.groq_api_key}"},
                          json={"model": model, "messages": messages, "max_completion_tokens": limit, "temperature": 0.2,
                                **({"reasoning_effort": "low"} if reasoning else {})})
    if r.status_code == 429:
        raise RuntimeError(f"groq 429: {r.text[:200]}")
    r.raise_for_status()
    d = r.json()
    text = d["choices"][0]["message"].get("content") or ""
    if not text.strip():
        raise RuntimeError(f"empty answer (finish_reason={d['choices'][0].get('finish_reason')})")
    return {"text": text, "tokens_in": d.get("usage", {}).get("prompt_tokens", 0),
            "tokens_out": d.get("usage", {}).get("completion_tokens", 0)}


async def _gemini(messages: list[dict], max_tokens: int, client: httpx.AsyncClient) -> dict:
    s = settings()
    if not s.gemini_api_key:
        raise RuntimeError("no GEMINI_API_KEY")
    system = "\n".join(m["content"] for m in messages if m["role"] == "system")
    contents = [{"role": "user" if m["role"] == "user" else "model", "parts": [{"text": m["content"]}]}
                for m in messages if m["role"] != "system"]
    gen: dict[str, Any] = {"maxOutputTokens": max_tokens, "temperature": 0.2}
    if "flash" in s.gemini_model:
        gen["thinkingConfig"] = {"thinkingBudget": 0}      # thinking would eat the output budget
    body: dict[str, Any] = {"contents": contents, "generationConfig": gen}
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}
    r = await client.post(GEMINI_URL.format(model=s.gemini_model), headers={"x-goog-api-key": s.gemini_api_key}, json=body)
    r.raise_for_status()
    d = r.json()
    text = "".join(p.get("text", "") for p in d["candidates"][0].get("content", {}).get("parts", []))
    if not text.strip():
        raise RuntimeError(f"empty answer (finishReason={d['candidates'][0].get('finishReason')})")
    u = d.get("usageMetadata", {})
    return {"text": text, "tokens_in": u.get("promptTokenCount", 0), "tokens_out": u.get("candidatesTokenCount", 0)}


async def complete(*, task: str, messages: list[dict], conn: asyncpg.Connection, fallback: str,
                   max_tokens: int = 400, size: str = "main", job_id=None, step_id=None, skill_id=None) -> dict:
    """Returns {text, provider, model, tokens_in, tokens_out, cache_hit, replay, fallback_used}."""
    s = settings()
    masked, table = [], {}
    for m in messages:
        t, tb = mask(m["content"]); table.update(tb); masked.append({"role": m["role"], "content": t})
    key = hashlib.sha256(json.dumps([task, size, masked], sort_keys=True).encode()).hexdigest()

    async def log(provider, model, res, *, cache_hit=False, replay=False, error=None, t0=None):
        await conn.execute(
            """INSERT INTO llm_calls (job_id, step_id, skill_id, provider, model, task, tokens_in, tokens_out, cache_hit, replay, latency_ms, error)
               VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12)""",
            job_id, step_id, skill_id, provider, model, task, res.get("tokens_in", 0), res.get("tokens_out", 0),
            cache_hit, replay, int((time.perf_counter() - (t0 or time.perf_counter())) * 1000), error)

    hit = await conn.fetchrow("SELECT model, response FROM llm_cache WHERE key=$1", key)
    if hit and not str(hit["response"].get("text", "")).strip():       # an empty answer cached by an older version
        await conn.execute("DELETE FROM llm_cache WHERE key=$1", key)
        hit = None
    if hit:
        res = hit["response"]
        await log("cache", hit["model"], {}, cache_hit=True)
        return {**res, "text": unmask(res["text"], table), "cache_hit": True, "replay": False, "tokens_in": 0, "tokens_out": 0}

    chain = []
    if s.groq_api_key:
        if size == "main":
            chain.append(("groq", s.groq_main_model))
        chain.append(("groq", s.groq_small_model))
    if s.gemini_api_key:
        chain.append(("gemini", s.gemini_model))
    errors = []
    async with httpx.AsyncClient(timeout=40) as client:
        for provider, model in chain:
            t0 = time.perf_counter()
            for attempt in range(2):
                try:
                    res = await (_groq(model, masked, max_tokens, client) if provider == "groq"
                                 else _gemini(masked, max_tokens, client))
                    out = {"text": res["text"].strip(), "provider": provider, "model": model}
                    await conn.execute("INSERT INTO llm_cache (key, model, response) VALUES ($1,$2,$3) ON CONFLICT (key) DO NOTHING",
                                       key, model, out)
                    await log(provider, model, res, t0=t0)
                    return {**out, "text": unmask(out["text"], table), "tokens_in": res["tokens_in"],
                            "tokens_out": res["tokens_out"], "cache_hit": False, "replay": False, "fallback_used": False}
                except Exception as e:  # noqa: BLE001 — every failure moves down the chain
                    errors.append(f"{provider}/{model}: {e}")
                    if "no " in str(e) and "API_KEY" in str(e):
                        break
            await log(provider, model, {}, error=errors[-1][:300], t0=t0)

    rep = await conn.fetchrow("SELECT response FROM replays WHERE task=$1 AND key=$2", task, key)
    if rep:
        await log("replay", "replay", {}, replay=True)
        return {"text": unmask(rep["response"]["text"], table), "provider": "replay", "model": "replay", "tokens_in": 0,
                "tokens_out": 0, "cache_hit": False, "replay": True, "fallback_used": False}
    await log("fallback", "template", {}, error="; ".join(errors)[:300])
    return {"text": fallback, "provider": "fallback", "model": "template", "tokens_in": 0, "tokens_out": 0,
            "cache_hit": False, "replay": False, "fallback_used": True, "errors": errors}
