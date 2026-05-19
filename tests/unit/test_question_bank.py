"""Tests for the question bank — seed from profile, recall, remember."""

from __future__ import annotations

from workflowai.apply.question_bank import recall, remember, seed_from_profile


PROFILE = {
    "answers": {
        "why_company": "I'm drawn to {company} because of impact and team.",
        "why_leaving": "Looking for better opportunities to grow.",
        "greatest_strength": "Building agentic systems end-to-end.",
        "ethnicity": "decline_to_state",
        "gender": "decline_to_state",
    },
}


def test_remember_and_recall(db):
    remember(db, question_text="Why are you interested in our company?",
              answer="Because we share values.")
    lookup = recall(db, "Why are you interested in our company?")
    assert lookup.found
    assert "values" in lookup.answer


def test_recall_miss_returns_not_found(db):
    lookup = recall(db, "Some never-seen question?")
    assert lookup.found is False


def test_recall_uses_question_signature(db):
    """Stop-word normalization should let near-variant questions match."""
    remember(db, question_text="Why are you interested in our company?",
              answer="ALPHA")
    # Different phrasing, same signature core (interested, company)
    lookup = recall(db, "Why interested in your company?")
    assert lookup.found is True
    assert lookup.answer == "ALPHA"


def test_seed_from_profile_inserts_canned_answers(db):
    n = seed_from_profile(db, PROFILE)
    assert n >= 5

    # Spot-check via recall
    lookup = recall(db, "Why are you interested in our company?")
    assert lookup.found
    assert "impact" in lookup.answer

    lookup = recall(db, "What is your greatest strength?")
    assert lookup.found
    assert "agentic" in lookup.answer


def test_seed_skips_empty_answers(db):
    profile = {"answers": {"why_company": "", "why_leaving": "real answer"}}
    n = seed_from_profile(db, profile)
    # Only why_leaving has content → maps to 2 keys (why_leaving, looking_for)
    assert n == 2


def test_mark_used_increments(db):
    remember(db, question_text="Why?", answer="Because.")
    for _ in range(3):
        recall(db, "Why?")
    # Verify uses counter incremented via direct DAO call
    from workflowai.db.dao import QuestionBankDAO
    from workflowai.utils.hashing import question_signature
    row = QuestionBankDAO.find(db, question_signature("Why?"))
    assert row["uses"] == 3
