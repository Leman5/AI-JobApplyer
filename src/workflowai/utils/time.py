"""Time helpers — IST and AEST both come up often."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
AEST = timezone(timedelta(hours=10))
AEDT = timezone(timedelta(hours=11))


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def now_iso() -> str:
    return now_utc().isoformat(timespec="seconds")


def now_ist() -> datetime:
    return datetime.now(IST)


def today_iso() -> str:
    return now_utc().date().isoformat()
