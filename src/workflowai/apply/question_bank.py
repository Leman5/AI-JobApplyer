"""Question bank — learn-once-reuse cache for form questions.

When the agent hits a question whose answer isn't covered by profile.yaml, it asks
the user via Telegram. The user replies; we sign the question, store the answer,
and reuse it forever.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any

from workflowai.db.dao import QuestionBankDAO
from workflowai.utils.hashing import question_signature


@dataclass
class QuestionLookup:
    found: bool
    answer: str | None = None
    confidence: float = 0.0
    source: str = ""

    @classmethod
    def miss(cls) -> "QuestionLookup":
        return cls(found=False)


def recall(conn: sqlite3.Connection, question_text: str) -> QuestionLookup:
    """Look up a previously-learned answer. Signatures are normalised lowercased
    stop-word-stripped tokens — see workflowai.utils.hashing.question_signature."""
    sig = question_signature(question_text)
    row = QuestionBankDAO.find(conn, sig)
    if row is None:
        return QuestionLookup.miss()
    QuestionBankDAO.mark_used(conn, sig)
    return QuestionLookup(
        found=True,
        answer=row["answer"],
        confidence=float(row["confidence"]),
        source=row["source"],
    )


def remember(
    conn: sqlite3.Connection,
    *,
    question_text: str,
    answer: str,
    source: str = "user_telegram_reply",
    confidence: float = 1.0,
) -> int:
    """Persist a new answer. Idempotent — same signature overwrites existing answer."""
    sig = question_signature(question_text)
    return QuestionBankDAO.upsert(
        conn,
        question_signature=sig,
        question_text=question_text,
        answer=answer,
        source=source,
        confidence=confidence,
    )


def seed_from_profile(conn: sqlite3.Connection, profile: dict[str, Any]) -> int:
    """Seed canned answers from profile.yaml so the agent can pull from them
    via recall() without ever asking the user. Returns rows inserted/updated."""
    answers = profile.get("answers", {}) or {}
    n = 0

    canned = [
        ("Why are you interested in our company?", answers.get("why_company", "")),
        ("Why do you want to work here?", answers.get("why_company", "")),
        ("Why are you leaving your current role?", answers.get("why_leaving", "")),
        ("Why are you looking for a new role?", answers.get("why_leaving", "")),
        ("What is your greatest strength?", answers.get("greatest_strength", "")),
        ("Tell us about a recent project.", answers.get("greatest_strength", "")),
    ]

    for question, answer in canned:
        ans = (answer or "").strip().strip('"')
        if not ans:
            continue
        remember(conn, question_text=question, answer=ans, source="profile", confidence=1.0)
        n += 1

    # Demographic decline answers
    decline_map = {
        "What is your ethnicity?": answers.get("ethnicity"),
        "What is your gender?": answers.get("gender"),
        "Veteran status?": answers.get("veteran_status"),
        "Do you have a disability?": answers.get("disability_status"),
    }
    for q, a in decline_map.items():
        if a:
            remember(conn, question_text=q, answer=str(a), source="profile", confidence=1.0)
            n += 1

    return n
