"""Tests for Telegram message templates and inline keyboards."""

from __future__ import annotations

import pytest

from workflowai.notifications.inline_keyboards import (
    ACTION_APPROVE,
    ACTION_EDIT_RETRY,
    ACTION_REJECT,
    decode_callback_data,
    dry_run_review_keyboard,
)
from workflowai.notifications.templates import (
    cost_alert_caption,
    daily_digest_markdown,
    dry_run_review_caption,
    linkedin_session_expired_caption,
    md_escape,
    submitted_caption,
    unknown_question_caption,
)


# ─── md_escape ───────────────────────────────────────────────────────────
def test_md_escape_escapes_specials():
    out = md_escape("Hello.world!")
    assert "\\." in out and "\\!" in out


def test_md_escape_empty():
    assert md_escape("") == ""
    assert md_escape(None) == ""


# ─── captions ────────────────────────────────────────────────────────────
def test_dry_run_caption_includes_app_id_and_fit():
    caption = dry_run_review_caption(app_id=42, role="AI Engineer", company="Stripe",
                                       fit_score=85, source="greenhouse")
    assert "app#42" in caption
    assert "AI Engineer" in caption
    assert "Stripe" in caption
    assert "fit=85/100" in caption
    assert len(caption) <= 1024              # Telegram caption limit


def test_dry_run_caption_handles_no_fit_score():
    caption = dry_run_review_caption(app_id=1, role="X", company="Y",
                                       fit_score=None, source="board")
    assert "fit=n/a" in caption


def test_submitted_caption():
    caption = submitted_caption(app_id=7, role="ML Engineer", company="Anthropic")
    assert "Submitted" in caption
    assert "app#7" in caption
    assert "ML Engineer" in caption


def test_unknown_question_caption_truncates_long_question():
    long_q = "Question " * 200                  # ~1800 chars
    caption = unknown_question_caption(app_id=1, role="X", company="Y",
                                         question=long_q)
    assert "..." in caption
    assert len(caption) <= 1024


def test_daily_digest_renders_stats():
    out = daily_digest_markdown({
        "applied_today": 5,
        "paused": 1,
        "pending_review": 2,
        "easy_apply_skipped": 3,
        "responses_24h": 0,
        "jobs_discovered": 27,
        "spend_today": 0.42,
    })
    assert "Applied today" in out
    assert "5" in out
    assert "27" in out
    assert "$0.4200" in out


def test_cost_alert_caption():
    out = cost_alert_caption(current_usd=150.0, cap_usd=200.0, percent=75)
    assert "$150.00" in out
    assert "$200.00" in out
    assert "75%" in out


def test_linkedin_session_expired_caption_present():
    out = linkedin_session_expired_caption()
    assert "install_chrome_profile" in out
    assert "resume_linkedin" in out


# ─── keyboards ───────────────────────────────────────────────────────────
def test_review_keyboard_has_three_buttons():
    kb = dry_run_review_keyboard(42)
    flat = [btn for row in kb.inline_keyboard for btn in row]
    assert len(flat) == 3
    labels = [btn.text for btn in flat]
    assert "Approve & Submit Live" in labels
    assert "Reject" in labels
    assert "Edit & Retry" in labels


def test_callback_data_encodes_app_id():
    kb = dry_run_review_keyboard(42)
    flat = [btn for row in kb.inline_keyboard for btn in row]
    actions = {decode_callback_data(b.callback_data) for b in flat}
    assert (ACTION_APPROVE, 42) in actions
    assert (ACTION_REJECT, 42) in actions
    assert (ACTION_EDIT_RETRY, 42) in actions


def test_callback_data_fits_under_64_bytes():
    """Telegram callback_data is hard-capped at 64 bytes. Verify our format
    stays under even for big app_ids."""
    kb = dry_run_review_keyboard(999999999)
    flat = [btn for row in kb.inline_keyboard for btn in row]
    for btn in flat:
        assert len(btn.callback_data.encode("utf-8")) < 64


def test_decode_callback_data_rejects_malformed():
    with pytest.raises(ValueError):
        decode_callback_data("not-valid")
    with pytest.raises(ValueError):
        decode_callback_data("")
