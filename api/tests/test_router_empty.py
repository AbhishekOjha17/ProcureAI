"""gpt-oss can spend its whole budget thinking and return empty content. That must count as a failure."""
import json

import httpx
import pytest

from app.config import settings
from app.llm import router


def _client(content, captured):
    def handler(req: httpx.Request):
        captured.append(json.loads(req.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": content}, "finish_reason": "length"}],
                                         "usage": {"prompt_tokens": 10, "completion_tokens": 400}})
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_empty_groq_answer_is_an_error(monkeypatch):
    monkeypatch.setattr(settings(), "groq_api_key", "test")
    sent = []
    async with _client("", sent) as c:
        with pytest.raises(RuntimeError, match="empty answer"):
            await router._groq("openai/gpt-oss-120b", [{"role": "user", "content": "hi"}], 400, c)
    body = sent[0]
    assert body["reasoning_effort"] == "low" and body["max_completion_tokens"] == 1200


@pytest.mark.asyncio
async def test_normal_groq_answer(monkeypatch):
    monkeypatch.setattr(settings(), "groq_api_key", "test")
    async with _client("Please confirm LB-13.", []) as c:
        res = await router._groq("openai/gpt-oss-20b", [{"role": "user", "content": "hi"}], 400, c)
    assert res["text"] == "Please confirm LB-13."
