"""Tests for the recruiter-response classifier — exercises the deterministic
pre-filter directly and the LLM path with a mocked AsyncOpenAI client."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from workflowai.notifications.response_classifier import (
    CLASSES,
    CLASSIFIER_SCHEMA,
    ClassificationResult,
    _pre_filter,
    classify_email,
)


# ─── pre-filter — pure regex, no API ─────────────────────────────────────
def test_prefilter_noreply_sender_is_autoreply():
    r = _pre_filter(from_addr="no-reply@greenhouse.io", subject="Application received", body_text="")
    assert r.classification == "autoreply"
    assert r.source == "regex"
    assert r.confidence >= 0.8


def test_prefilter_donotreply_variants():
    for addr in ["donotreply@x.com", "DO_NOT_REPLY@example.com", "noreply@stripe.com"]:
        r = _pre_filter(from_addr=addr, subject="Application", body_text="")
        assert r is not None
        assert r.classification == "autoreply"


def test_prefilter_application_received_subject():
    r = _pre_filter(from_addr="recruiter@anthropic.com",
                     subject="We received your application for AI Engineer",
                     body_text="")
    assert r is not None
    assert r.classification == "autoreply"


def test_prefilter_thanks_for_applying_subject():
    r = _pre_filter(from_addr="hr@stripe.com", subject="Thanks for applying!", body_text="")
    assert r is not None
    assert r.classification == "autoreply"


def test_prefilter_unfortunately_rejection():
    r = _pre_filter(
        from_addr="recruiter@figma.com",
        subject="Update on your application",
        body_text="Hi Leman, unfortunately we've decided to move forward with other candidates.",
    )
    assert r is not None
    assert r.classification == "rejection"


def test_prefilter_we_regret_to_inform():
    r = _pre_filter(
        from_addr="careers@databricks.com",
        subject="Re: Application",
        body_text="We regret to inform you that we won't be proceeding with your application.",
    )
    assert r is not None
    assert r.classification == "rejection"


def test_prefilter_interview_does_not_match():
    """Interview invitations should fall through to LLM — too varied to regex."""
    r = _pre_filter(
        from_addr="recruiter@stripe.com",
        subject="Stripe + Leman — schedule a chat?",
        body_text="Hi Leman, would you have 30 minutes for a quick intro call this week?",
    )
    assert r is None


def test_prefilter_generic_does_not_match():
    r = _pre_filter(from_addr="hr@x.com", subject="Question for you", body_text="Are you still interested?")
    assert r is None


# ─── schema sanity ───────────────────────────────────────────────────────
def test_classifier_schema_classes_match_code():
    enum = CLASSIFIER_SCHEMA["schema"]["properties"]["classification"]["enum"]
    assert set(enum) == set(CLASSES)
    assert CLASSIFIER_SCHEMA["strict"] is True


# ─── LLM path with mocked client ─────────────────────────────────────────
def _mock_openai_client(content: dict, prompt_tokens=400, completion_tokens=60, cached=200):
    mock_choice = SimpleNamespace(
        message=SimpleNamespace(content=json.dumps(content)),
        finish_reason="stop",
    )
    mock_usage = SimpleNamespace(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=prompt_tokens + completion_tokens,
        prompt_tokens_details=SimpleNamespace(cached_tokens=cached),
    )
    client = MagicMock()
    client.chat = MagicMock()
    client.chat.completions = MagicMock()
    client.chat.completions.create = AsyncMock(return_value=SimpleNamespace(
        choices=[mock_choice], usage=mock_usage,
    ))
    return client


@pytest.mark.asyncio
async def test_classify_interview_via_llm():
    client = _mock_openai_client({
        "classification": "interview_invite",
        "confidence": 0.92,
        "reason": "Email explicitly invites a Zoom interview slot.",
    })
    r = await classify_email(
        client,
        from_addr="recruiter@stripe.com",
        subject="Interview invitation — Stripe AI Engineer",
        body_text="Hi Leman, we'd love to invite you for a 60-min interview next Tuesday at 2pm UTC.",
    )
    assert r.classification == "interview_invite"
    assert r.source == "llm"
    assert r.confidence == 0.92
    assert r.cached_input_tokens == 200


@pytest.mark.asyncio
async def test_classify_offer_via_llm():
    client = _mock_openai_client({
        "classification": "offer",
        "confidence": 0.95,
        "reason": "Email contains a formal offer letter attachment.",
    })
    r = await classify_email(
        client,
        from_addr="hr@anthropic.com",
        subject="Offer for AI Engineer role",
        body_text="Congratulations! We're pleased to extend an offer of employment...",
    )
    assert r.classification == "offer"


@pytest.mark.asyncio
async def test_classify_prefilter_short_circuits_llm():
    """When the regex pre-filter matches, no LLM call should be made."""
    client = _mock_openai_client({"classification": "other", "confidence": 1.0, "reason": ""})
    r = await classify_email(
        client,
        from_addr="no-reply@workday.com",
        subject="Application Confirmation",
        body_text="We have received your application.",
    )
    assert r.classification == "autoreply"
    assert r.source == "regex"
    # Critical: the mocked OpenAI client must NOT have been called
    client.chat.completions.create.assert_not_called()


@pytest.mark.asyncio
async def test_classify_handles_bad_llm_json():
    """If gpt-4o-mini returns malformed JSON, classifier returns 'other' with error reason."""
    client = MagicMock()
    client.chat = MagicMock()
    client.chat.completions = MagicMock()
    client.chat.completions.create = AsyncMock(return_value=SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="not json"),
                                  finish_reason="stop")],
        usage=None,
    ))
    r = await classify_email(
        client,
        from_addr="recruiter@x.com",
        subject="Quick chat?",
        body_text="Are you available for an intro call?",
    )
    assert r.classification == "other"
    assert "json_decode" in r.reason
