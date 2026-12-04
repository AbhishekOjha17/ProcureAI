"""In-process event bus for live screens (SSE). Not durable: missed events are replayed from trace_spans."""
import asyncio
from collections import defaultdict
from typing import Any

_subs: dict[str, set[asyncio.Queue]] = defaultdict(set)


def subscribe(topic: str) -> asyncio.Queue:
    q: asyncio.Queue = asyncio.Queue(maxsize=1000)
    _subs[topic].add(q)
    return q


def unsubscribe(topic: str, q: asyncio.Queue) -> None:
    _subs[topic].discard(q)


async def publish(job_id: Any, event: dict) -> None:
    for topic in ([str(job_id)] if job_id else []) + ["all"]:
        for q in list(_subs.get(topic, ())):
            try:
                q.put_nowait({**event, "job_id": str(job_id) if job_id else None})
            except asyncio.QueueFull:
                pass
