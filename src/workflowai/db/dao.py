"""Thin DAO per table. No ORM — direct SQL through sqlite3.

Connections are short-lived; callers either pass a `conn` explicitly (for
transactional batches) or use `connect()` which returns a Row-factory connection.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def connect(db_path: str | Path) -> sqlite3.Connection:
    """Open a connection with Row factory + foreign keys enforced."""
    conn = sqlite3.connect(str(db_path), detect_types=sqlite3.PARSE_DECLTYPES)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _today_iso() -> str:
    return datetime.now(timezone.utc).date().isoformat()


# ─────────────────────────────────────────────────────────────────────────
# CompanyDAO
# ─────────────────────────────────────────────────────────────────────────
class CompanyDAO:
    @staticmethod
    def upsert(conn: sqlite3.Connection, *, name: str, ats_provider: str, ats_slug: str,
               tier: str = "other", homepage: str | None = None, notes: str | None = None,
               active: bool = True) -> int:
        cur = conn.execute(
            """
            INSERT INTO companies (name, ats_provider, ats_slug, tier, homepage, notes, active)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(ats_provider, ats_slug) DO UPDATE SET
                name = excluded.name,
                tier = excluded.tier,
                homepage = COALESCE(excluded.homepage, companies.homepage),
                notes = COALESCE(excluded.notes, companies.notes),
                active = excluded.active
            RETURNING id
            """,
            (name, ats_provider, ats_slug, tier, homepage, notes, 1 if active else 0),
        )
        row = cur.fetchone()
        conn.commit()
        return int(row[0])

    @staticmethod
    def list_active(conn: sqlite3.Connection) -> list[sqlite3.Row]:
        return list(conn.execute("SELECT * FROM companies WHERE active = 1 ORDER BY tier, name"))

    @staticmethod
    def get_by_slug(conn: sqlite3.Connection, ats_provider: str, ats_slug: str) -> sqlite3.Row | None:
        return conn.execute(
            "SELECT * FROM companies WHERE ats_provider = ? AND ats_slug = ?",
            (ats_provider, ats_slug),
        ).fetchone()

    @staticmethod
    def count(conn: sqlite3.Connection) -> int:
        return conn.execute("SELECT COUNT(*) FROM companies WHERE active = 1").fetchone()[0]


# ─────────────────────────────────────────────────────────────────────────
# JobDAO
# ─────────────────────────────────────────────────────────────────────────
class JobDAO:
    @staticmethod
    def insert(conn: sqlite3.Connection, **fields: Any) -> int | None:
        """Insert a job; returns id, or None if `canonical_hash` already existed."""
        if "raw_json" in fields and not isinstance(fields["raw_json"], str):
            fields["raw_json"] = json.dumps(fields["raw_json"], default=str)

        cols = ", ".join(fields.keys())
        placeholders = ", ".join(["?"] * len(fields))
        cur = conn.execute(
            f"INSERT OR IGNORE INTO jobs ({cols}) VALUES ({placeholders}) RETURNING id",
            tuple(fields.values()),
        )
        row = cur.fetchone()
        conn.commit()
        return int(row[0]) if row else None

    @staticmethod
    def get(conn: sqlite3.Connection, job_id: int) -> sqlite3.Row | None:
        return conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()

    @staticmethod
    def count_recent(conn: sqlite3.Connection, days: int = 7) -> int:
        return conn.execute(
            "SELECT COUNT(*) FROM jobs WHERE discovered_at >= datetime('now', ?)",
            (f"-{days} days",),
        ).fetchone()[0]

    @staticmethod
    def unscored(conn: sqlite3.Connection, limit: int = 100) -> list[sqlite3.Row]:
        return list(conn.execute(
            """
            SELECT j.* FROM jobs j
            LEFT JOIN scores s ON s.job_id = j.id
            WHERE s.id IS NULL
            ORDER BY j.discovered_at DESC
            LIMIT ?
            """,
            (limit,),
        ))


# ─────────────────────────────────────────────────────────────────────────
# ScoreDAO
# ─────────────────────────────────────────────────────────────────────────
class ScoreDAO:
    @staticmethod
    def insert(conn: sqlite3.Connection, *, job_id: int, fit_score: int, decision: str,
               reasons: dict[str, Any], model: str,
               prompt_tokens: int | None = None, completion_tokens: int | None = None,
               cached_input_tokens: int | None = None) -> int:
        cur = conn.execute(
            """
            INSERT INTO scores (job_id, fit_score, decision, reasons_json, model,
                                prompt_tokens, completion_tokens, cached_input_tokens)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            RETURNING id
            """,
            (job_id, fit_score, decision, json.dumps(reasons), model,
             prompt_tokens, completion_tokens, cached_input_tokens),
        )
        row = cur.fetchone()
        conn.commit()
        return int(row[0])

    @staticmethod
    def decision_breakdown(conn: sqlite3.Connection) -> dict[str, int]:
        rows = conn.execute("SELECT decision, COUNT(*) FROM scores GROUP BY decision").fetchall()
        return {row[0]: row[1] for row in rows}

    @staticmethod
    def cached_token_total(conn: sqlite3.Connection) -> int:
        row = conn.execute(
            "SELECT COALESCE(SUM(cached_input_tokens), 0) FROM scores"
        ).fetchone()
        return int(row[0])


# ─────────────────────────────────────────────────────────────────────────
# ApplicationDAO
# ─────────────────────────────────────────────────────────────────────────
class ApplicationDAO:
    @staticmethod
    def create(conn: sqlite3.Connection, *, job_id: int, mode: str,
               status: str = "queued") -> int:
        cur = conn.execute(
            "INSERT INTO applications (job_id, mode, status) VALUES (?, ?, ?) RETURNING id",
            (job_id, mode, status),
        )
        app_id = int(cur.fetchone()[0])
        conn.commit()
        return app_id

    @staticmethod
    def get(conn: sqlite3.Connection, app_id: int) -> sqlite3.Row | None:
        return conn.execute("SELECT * FROM applications WHERE id = ?", (app_id,)).fetchone()

    @staticmethod
    def update(conn: sqlite3.Connection, app_id: int, **fields: Any) -> None:
        if not fields:
            return
        if "agent_steps_json" in fields and not isinstance(fields["agent_steps_json"], (str, type(None))):
            fields["agent_steps_json"] = json.dumps(fields["agent_steps_json"], default=str)
        sets = ", ".join(f"{k} = ?" for k in fields.keys())
        conn.execute(f"UPDATE applications SET {sets} WHERE id = ?", (*fields.values(), app_id))
        conn.commit()

    @staticmethod
    def has_live_application(conn: sqlite3.Connection, job_id: int) -> bool:
        row = conn.execute(
            """
            SELECT 1 FROM applications
            WHERE job_id = ? AND mode = 'live' AND status IN ('submitted', 'running', 'approved_after_review')
            LIMIT 1
            """,
            (job_id,),
        ).fetchone()
        return row is not None

    @staticmethod
    def count_today(conn: sqlite3.Connection) -> int:
        return conn.execute(
            "SELECT COUNT(*) FROM applications WHERE date(started_at) = date('now')"
        ).fetchone()[0]

    @staticmethod
    def pending_review(conn: sqlite3.Connection) -> list[sqlite3.Row]:
        return list(conn.execute(
            """
            SELECT a.*, j.title, j.company_name, j.apply_url
            FROM applications a
            JOIN jobs j ON j.id = a.job_id
            WHERE a.status = 'filled_pending_review'
            ORDER BY a.started_at DESC
            """,
        ))


# ─────────────────────────────────────────────────────────────────────────
# ResponseDAO
# ─────────────────────────────────────────────────────────────────────────
class ResponseDAO:
    @staticmethod
    def insert(conn: sqlite3.Connection, **fields: Any) -> int | None:
        cols = ", ".join(fields.keys())
        placeholders = ", ".join(["?"] * len(fields))
        cur = conn.execute(
            f"INSERT OR IGNORE INTO responses ({cols}) VALUES ({placeholders}) RETURNING id",
            tuple(fields.values()),
        )
        row = cur.fetchone()
        conn.commit()
        return int(row[0]) if row else None

    @staticmethod
    def count_recent(conn: sqlite3.Connection, days: int = 7) -> int:
        return conn.execute(
            "SELECT COUNT(*) FROM responses WHERE received_at >= datetime('now', ?)",
            (f"-{days} days",),
        ).fetchone()[0]


# ─────────────────────────────────────────────────────────────────────────
# QuestionBankDAO
# ─────────────────────────────────────────────────────────────────────────
class QuestionBankDAO:
    @staticmethod
    def upsert(conn: sqlite3.Connection, *, question_signature: str, question_text: str,
               answer: str, source: str, confidence: float = 1.0) -> int:
        cur = conn.execute(
            """
            INSERT INTO question_bank (question_signature, question_text, answer, source, confidence)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(question_signature) DO UPDATE SET
                answer = excluded.answer,
                source = excluded.source,
                confidence = excluded.confidence
            RETURNING id
            """,
            (question_signature, question_text, answer, source, confidence),
        )
        row = cur.fetchone()
        conn.commit()
        return int(row[0])

    @staticmethod
    def find(conn: sqlite3.Connection, question_signature: str) -> sqlite3.Row | None:
        return conn.execute(
            "SELECT * FROM question_bank WHERE question_signature = ?",
            (question_signature,),
        ).fetchone()

    @staticmethod
    def mark_used(conn: sqlite3.Connection, question_signature: str) -> None:
        conn.execute(
            """
            UPDATE question_bank
            SET uses = uses + 1, last_used_at = ?
            WHERE question_signature = ?
            """,
            (_now_iso(), question_signature),
        )
        conn.commit()

    @staticmethod
    def all(conn: sqlite3.Connection) -> list[sqlite3.Row]:
        return list(conn.execute(
            "SELECT * FROM question_bank ORDER BY uses DESC, created_at DESC"
        ))


# ─────────────────────────────────────────────────────────────────────────
# LinkedInRateLimitDAO
# ─────────────────────────────────────────────────────────────────────────
class LinkedInRateLimitDAO:
    @staticmethod
    def get_today(conn: sqlite3.Connection) -> sqlite3.Row:
        day = _today_iso()
        conn.execute(
            "INSERT OR IGNORE INTO linkedin_rate_limit (day) VALUES (?)",
            (day,),
        )
        conn.commit()
        return conn.execute(
            "SELECT * FROM linkedin_rate_limit WHERE day = ?",
            (day,),
        ).fetchone()

    @staticmethod
    def increment(conn: sqlite3.Connection, *, search_queries: int = 0, jobs_scraped: int = 0) -> None:
        day = _today_iso()
        conn.execute(
            "INSERT OR IGNORE INTO linkedin_rate_limit (day) VALUES (?)",
            (day,),
        )
        conn.execute(
            """
            UPDATE linkedin_rate_limit
            SET search_queries = search_queries + ?,
                jobs_scraped = jobs_scraped + ?
            WHERE day = ?
            """,
            (search_queries, jobs_scraped, day),
        )
        conn.commit()

    @staticmethod
    def pause_for_days(conn: sqlite3.Connection, days: int) -> None:
        day = _today_iso()
        conn.execute(
            "INSERT OR IGNORE INTO linkedin_rate_limit (day) VALUES (?)",
            (day,),
        )
        conn.execute(
            "UPDATE linkedin_rate_limit SET paused_until = datetime('now', ?) WHERE day = ?",
            (f"+{days} days", day),
        )
        conn.commit()


def bulk_seed_companies(conn: sqlite3.Connection, companies: Iterable[dict[str, Any]]) -> int:
    """Convenience: load entries from companies.yaml at startup. Returns count inserted/updated."""
    n = 0
    for c in companies:
        CompanyDAO.upsert(
            conn,
            name=c["name"],
            ats_provider=c["ats_provider"],
            ats_slug=c["ats_slug"],
            tier=c.get("tier", "other"),
            homepage=c.get("homepage"),
            notes=c.get("notes"),
            active=bool(c.get("active", True)),
        )
        n += 1
    return n
