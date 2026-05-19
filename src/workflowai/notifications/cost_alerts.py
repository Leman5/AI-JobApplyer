"""Cost alert tripwires — fire Telegram pings at 50/80/95% of the monthly OpenAI cap.

Each threshold fires at most ONCE per calendar month so we don't spam the user.
State is persisted in a tiny key/value table embedded in the existing DB.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone

import structlog

from workflowai.notifications.telegram_bot import get_bot
from workflowai.notifications.templates import cost_alert_caption

log = structlog.get_logger(__name__)

# Thresholds (percent of cap) that fire alerts. Ascending order.
THRESHOLDS = (50, 80, 95)


@dataclass
class AlertVerdict:
    fired: list[int]                                # which percent thresholds we just notified for


def _ensure_table(conn: sqlite3.Connection) -> None:
    """Create cost_alerts_state if missing — small key/value table for per-month
    tripwire tracking. Keeps the main schema clean."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS cost_alerts_state (
            month       TEXT NOT NULL,                 -- 'YYYY-MM'
            threshold   INTEGER NOT NULL,              -- 50, 80, 95
            fired_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (month, threshold)
        )
    """)
    conn.commit()


def _current_month() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


def get_already_fired_thresholds(conn: sqlite3.Connection) -> set[int]:
    """Which thresholds have already fired this month."""
    _ensure_table(conn)
    rows = conn.execute(
        "SELECT threshold FROM cost_alerts_state WHERE month = ?",
        (_current_month(),),
    ).fetchall()
    return {int(r[0]) for r in rows}


def _record_fired(conn: sqlite3.Connection, threshold: int) -> None:
    _ensure_table(conn)
    conn.execute(
        "INSERT OR IGNORE INTO cost_alerts_state (month, threshold) VALUES (?, ?)",
        (_current_month(), threshold),
    )
    conn.commit()


async def maybe_alert(
    conn: sqlite3.Connection,
    *,
    current_usd: float,
    cap_usd: float,
    send: bool = True,
) -> AlertVerdict:
    """Check the current spend against the configured cap. If we've crossed any
    threshold that hasn't fired this month yet, send a Telegram alert and record
    the firing so we don't spam.

    Args:
        send: if False, just compute which thresholds WOULD fire (testability).

    Returns the list of thresholds that fired in THIS call (may be empty).
    """
    if cap_usd <= 0:
        return AlertVerdict(fired=[])
    percent = (current_usd / cap_usd) * 100
    already = get_already_fired_thresholds(conn)

    just_fired: list[int] = []
    for thresh in THRESHOLDS:
        if percent >= thresh and thresh not in already:
            just_fired.append(thresh)
            _record_fired(conn, thresh)
            if send:
                caption = cost_alert_caption(
                    current_usd=current_usd,
                    cap_usd=cap_usd,
                    percent=thresh,
                )
                try:
                    await get_bot().send_text(caption)
                    log.info("cost_alert.sent", threshold=thresh, current_usd=round(current_usd, 4),
                              percent=round(percent, 1))
                except Exception as e:                  # noqa: BLE001
                    log.error("cost_alert.send_failed", error=str(e), threshold=thresh)

    return AlertVerdict(fired=just_fired)
