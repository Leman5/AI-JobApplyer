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

    # Phase 6: spend math is now MODEL-AWARE (gpt-4o vs gpt-4o-mini) AND
    # includes apply-runner cost from `applications.llm_cost_usd`. Previously
    # only scoring cost was tracked, and only at gpt-4o pricing.
    #
    # Per-million-token rates:
    #   gpt-4o:      input $2.50, cached $1.25, output $10.00
    #   gpt-4o-mini: input $0.15, cached $0.075, output $0.60
    scoring_spend_sql = (
        "COALESCE(SUM("
        "  CASE WHEN model LIKE 'gpt-4o-mini%' "
        "       THEN (prompt_tokens - COALESCE(cached_input_tokens, 0)) * 0.15e-6"
        "            + COALESCE(cached_input_tokens, 0) * 0.075e-6"
        "            + COALESCE(completion_tokens, 0) * 0.60e-6"
        "       ELSE (prompt_tokens - COALESCE(cached_input_tokens, 0)) * 2.50e-6"
        "            + COALESCE(cached_input_tokens, 0) * 1.25e-6"
        "            + COALESCE(completion_tokens, 0) * 10.00e-6"
        "  END"
        "), 0)"
    )

    scoring_today = float(_scalar(
        conn,
        f"SELECT {scoring_spend_sql} FROM scores WHERE date(scored_at) = date('now') "
        "AND model LIKE 'gpt-%' AND model NOT LIKE '%error%'",
    ))
    scoring_mtd = float(_scalar(
        conn,
        f"SELECT {scoring_spend_sql} FROM scores WHERE strftime('%Y-%m', scored_at) = strftime('%Y-%m', 'now') "
        "AND model LIKE 'gpt-%' AND model NOT LIKE '%error%'",
    ))
    apply_today = float(_scalar(
        conn,
        "SELECT COALESCE(SUM(llm_cost_usd), 0) FROM applications "
        "WHERE date(started_at) = date('now')",
    ))
    apply_mtd = float(_scalar(
        conn,
        "SELECT COALESCE(SUM(llm_cost_usd), 0) FROM applications "
        "WHERE strftime('%Y-%m', started_at) = strftime('%Y-%m', 'now')",
    ))

    s.spend_today = scoring_today + apply_today
    s.spend_month_to_date = scoring_mtd + apply_mtd

    return s
