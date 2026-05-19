"""Scorer tests with mocked OpenAI client — never hits live API."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from workflowai.scoring.scorer import ScoreResult, score_job

PROFILE = {
    "target": {"titles": ["AI Engineer"], "locations": [{"country": "AU"}]},
    "work_authorization": {"australia": {"requires_sponsorship": False}},
    "experience": {"years_total": 4, "years_ai_specific": 4,
                   "summary": "AI engineer", "skills": {"primary": ["Python"]}},
    "compensation": {"minimum_aud_annual": 100000, "minimum_inr_annual": 2700000},
    "guardrails": {"hard_no_companies": []},
}

JOB = {
    "id": 99,
    "company_name": "Stripe",
    "title": "AI Engineer",
    "country": "AU",
    "remote": 1,
    "location": "Sydney",
    "description": "Build agentic AI with Python and LangChain. RAG over enterprise docs.",
    "salary_min": None,
    "salary_max": None,
    "salary_currency": None,
    "employment_type": "full_time",
    "source": "greenhouse",
}


def _build_mock_client(*, content: str, prompt_tokens: int = 1500,
                       completion_tokens: int = 200, cached_tokens: int = 1200):
    """Construct an AsyncMock OpenAI client whose chat.completions.create returns a stub."""
    mock_choice = SimpleNamespace(
        message=SimpleNamespace(content=content),
        finish_reason="stop",
        index=0,
    )
    mock_usage = SimpleNamespace(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=prompt_tokens + completion_tokens,
        prompt_tokens_details=SimpleNamespace(cached_tokens=cached_tokens),
    )
    mock_response = SimpleNamespace(choices=[mock_choice], usage=mock_usage)

    client = MagicMock()
    client.chat = MagicMock()
    client.chat.completions = MagicMock()
    client.chat.completions.create = AsyncMock(return_value=mock_response)
    client.close = AsyncMock()
    return client


@pytest.mark.asyncio
async def test_score_job_happy_path():
    payload = {
        "fit_score": 85,
        "decision": "apply",
        "rubric_breakdown": {
            "title_match": 25, "skills_overlap": 22, "location_policy_fit": 15,
            "seniority": 10, "salary": 5, "hard_no_penalty": 15, "visa_blocker": False,
        },
        "reasons": {"pros": ["AI Engineer match", "Python + LangChain in JD"], "cons": []},
        "matched_skills": ["Python", "LangChain", "RAG", "agentic"],
    }
    client = _build_mock_client(content=json.dumps(payload))

    result = await score_job(client, JOB, PROFILE, company_tier="big_product_global")
    assert isinstance(result, ScoreResult)
    assert result.decision == "apply"
    assert result.fit_score == 85
    assert result.error is None
    assert result.cached_input_tokens == 1200
    assert result.payload["matched_skills"] == ["Python", "LangChain", "RAG", "agentic"]
    assert result.usd_cost > 0


@pytest.mark.asyncio
async def test_score_job_review_decision():
    payload = {
        "fit_score": 62,
        "decision": "review",
        "rubric_breakdown": {
            "title_match": 18, "skills_overlap": 14, "location_policy_fit": 15,
            "seniority": 8, "salary": 5, "hard_no_penalty": 15, "visa_blocker": False,
        },
        "reasons": {"pros": ["Remote AU role"], "cons": ["Title is adjacent, not exact match"]},
        "matched_skills": ["Python"],
    }
    client = _build_mock_client(content=json.dumps(payload))

    result = await score_job(client, JOB, PROFILE, company_tier=None)
    assert result.decision == "review"
    assert result.fit_score == 62


@pytest.mark.asyncio
async def test_score_job_handles_invalid_json():
    client = _build_mock_client(content="not valid json at all")
    result = await score_job(client, JOB, PROFILE, company_tier=None)
    assert result.error is not None
    assert "json_decode" in result.error
    assert result.decision == "skip"


@pytest.mark.asyncio
async def test_score_job_passes_company_tier_to_user_msg():
    """The Structured Outputs prompt sends COMPANY_TIER — verify our call uses the right
    value (we can inspect the captured `messages` arg)."""
    payload = {
        "fit_score": 50, "decision": "review",
        "rubric_breakdown": {"title_match": 0, "skills_overlap": 0, "location_policy_fit": 0,
                              "seniority": 0, "salary": 0, "hard_no_penalty": 0, "visa_blocker": False},
        "reasons": {"pros": [], "cons": []},
        "matched_skills": [],
    }
    client = _build_mock_client(content=json.dumps(payload))

    await score_job(client, JOB, PROFILE, company_tier="big_product_indian")

    call_kwargs = client.chat.completions.create.call_args.kwargs
    messages = call_kwargs["messages"]
    user_content = messages[1]["content"]
    assert "COMPANY_TIER: big_product_indian" in user_content


@pytest.mark.asyncio
async def test_score_job_uses_structured_outputs():
    """Verify we're calling the API with json_schema response_format (Structured Outputs)."""
    payload = {
        "fit_score": 70, "decision": "apply",
        "rubric_breakdown": {"title_match": 0, "skills_overlap": 0, "location_policy_fit": 0,
                              "seniority": 0, "salary": 0, "hard_no_penalty": 0, "visa_blocker": False},
        "reasons": {"pros": [], "cons": []},
        "matched_skills": [],
    }
    client = _build_mock_client(content=json.dumps(payload))
    await score_job(client, JOB, PROFILE, company_tier=None)

    call_kwargs = client.chat.completions.create.call_args.kwargs
    rf = call_kwargs["response_format"]
    assert rf["type"] == "json_schema"
    assert rf["json_schema"]["strict"] is True
    assert rf["json_schema"]["name"] == "JobFitScore"


def test_usd_cost_calculation():
    """gpt-4o pricing: $2.50/M input, $1.25/M cached, $10/M output."""
    r = ScoreResult(
        job_id=1, decision="apply", fit_score=80, payload={}, model="gpt-4o",
        prompt_tokens=2000, completion_tokens=200, cached_input_tokens=1500,
    )
    # 500 non-cached input * 2.5/M = $0.00125
    # 1500 cached input * 1.25/M  = $0.001875
    # 200 output * 10/M           = $0.002
    expected = 500 * 2.5e-6 + 1500 * 1.25e-6 + 200 * 10e-6
    assert abs(r.usd_cost - expected) < 1e-9
