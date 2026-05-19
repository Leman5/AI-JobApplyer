"""Pure functions that build the daily digest stats dict from the DB.

Separated from pipelines/digest_cmd.py so we can unit-test the calculation
without Telegram or CLI overhead.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass


@dataclass
class DigestStats:
    """Counts surfaced in the daily 21:00 IST Telegram message."""
    applied_today: int = 0          # status='submitted' AND mode='live' AND today
    paused: int = 0                  # status='blocked_unknown_question'
    pending_review: int = 0          # status='filled_pending_review'
    rejected_by_user: int = 0        # status='rejected_by_user' today
    failed: int = 0                  # status='failed' today
    easy_apply_skipped: int = 0      # filter reason 'linkedin_easy_apply_only' today
    responses_24h: int = 0           # responses received in last 24h
    jobs_discovered: int = 0         # new rows in jobs today
    scored_today: int = 0            # new scores today (filter + LLM)
    llm_scored_today: int = 0        # only LLM-scored today
    spend_today: float = 0.0         # USD this calendar day from scores.* + apply LLM
    spend_month_to_date: float = 0.0
    spend_cap_usd: float = 200.0     # config default

    def as_dict(self) -> dict:
        return self.__dict__.copy()


def _scalar(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> int | float:
    row = conn.execute(sql, params).fetchone()
    return row[0] if row else 0


def build_digest(conn: sqlite3.Connection, *, spend_cap_usd: float = 200.0) -> DigestStats:
    """Read the DB and compute today's stats. All "today" filters use the
    `date('now')` SQLite function (which is UTC by default — fine for daily
    granularity since we don't cross day boundaries within a digest)."""
    s = DigestStats(spend_cap_usd=spend_cap_usd)

    s.applied_today = _scalar(
        conn,
        "SELECT COUNT(*) FROM applications WHERE date(started_at) = date('now') "
        "AND mode = 'live' AND status = 'submitted'",
    )
    s.paused = _scalar(
        conn,
        "SELECT COUNT(*) FROM applications WHERE status = 'blocked_unknown_question'",
    )
    s.pending_review = _scalar(
        conn,
        "SELECT COUNT(*) FROM applications WHERE status = 'filled_pending_review'",
    )
    s.rejected_by_user = _scalar(
        conn,
        "SELECT COUNT(*) FROM applications WHERE date(started_at) = date('now') "
        "AND status = 'rejected_by_user'",
    )
    s.failed = _scalar(
        conn,
        "SELECT COUNT(*) FROM applications WHERE date(started_at) = date('now') "
        "AND status = 'failed'",
    )
    s.easy_apply_skipped = _scalar(
        conn,
        "SELECT COUNT(*) FROM scores WHERE date(scored_at) = date('now') "
        "AND model = 'filter' AND reasons_json LIKE '%easy_apply_only%'",
    )
    s.responses_24h = _scalar(
        conn,
        "SELECT COUNT(*) FROM responses WHERE received_at >= datetime('now', '-24 hours')",
    )
    s.jobs_discovered = _scalar(
        conn,
        "SELECT COUNT(*) FROM jobs WHERE date(discovered_at) = date('now')",
    )
    s.scored_today = _scalar(
        conn,
        "SELECT COUNT(*) FROM scores WHERE date(scored_at) = date('now')",
    )
    s.llm_scored_today = _scalar(
        conn,
        "SELECT COUNT(*) FROM scores WHERE date(scored_at) = date('now') "
        "AND model LIKE 'gpt-%' AND model NOT LIKE '%error%'",
    )

    # Spend = sum across all LLM-scored rows. gpt-4o pricing applies; this
    # query has to mirror dashboard/app.py's spend SQL or the two will drift.
    spend_sql = (
        "COALESCE(SUM("
        "  (prompt_tokens - COALESCE(cached_input_tokens, 0)) * 2.50e-6"
        " + COALESCE(cached_input_tokens, 0) * 1.25e-6"
        " + COALESCE(completion_tokens, 0) * 10.00e-6"
        "), 0)"
    )
    s.spend_today = float(_scalar(
        conn,
        f"SELECT {spend_sql} FROM scores WHERE date(scored_at) = date('now') "
        "AND model LIKE 'gpt-%' AND model NOT LIKE '%error%'",
    ))
    s.spend_month_to_date = float(_scalar(
        conn,
        f"SELECT {spend_sql} FROM scores WHERE strftime('%Y-%m', scored_at) = strftime('%Y-%m', 'now') "
        "AND model LIKE 'gpt-%' AND model NOT LIKE '%error%'",
    ))

    return s
