"""All code reads time from here. In demo mode the clock can be moved forward (POST /api/v1/demo/clock/advance)."""
from datetime import date, datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
_offset = timedelta(0)


def now() -> datetime:
    return datetime.now(IST) + _offset


def today() -> date:
    return now().date()


def advance(days: float) -> datetime:
    global _offset
    _offset += timedelta(days=days)
    return now()


def reset() -> None:
    global _offset
    _offset = timedelta(0)
