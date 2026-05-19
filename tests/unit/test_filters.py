"""Tests for the deterministic pre-filter (stage 1 of scoring funnel)."""

from __future__ import annotations

from datetime import date

import pytest

from workflowai.scoring.filters import evaluate_filter

# ─── shared fixture profile ──────────────────────────────────────────────
PROFILE = {
    "target": {
        "titles": ["AI Engineer", "ML Engineer"],
        "exclude_titles": ["Manager", "Director", "Data Analyst"],
        "must_have_keywords": ["python"],
        "hard_no_keywords": ["unpaid", "MLM", "crypto trading bot"],
        "locations": [
            {"country": "AU", "remote_only": True, "onsite_ok": True},
            {"country": "IN", "remote_only": True, "onsite_ok": False,
             "onsite_exception_for_tiers": ["faang", "big_product_global", "big_product_indian"]},
        ],
    },
    "work_authorization": {
        "australia": {
            "right_to_work": True,
            "requires_sponsorship": False,
            "visa_expiry": "2028-02-28",
        },
    },
    "compensation": {
        "minimum_aud_annual": 100000,
        "minimum_inr_annual": 2700000,
    },
    "guardrails": {
        "hard_no_companies": ["Coditas", "Tata Consultancy Services"],
    },
}


def _job(**overrides):
    base = {
        "id": 1,
        "title": "AI Engineer",
        "company_name": "Anthropic",
        "country": "AU",
        "remote": 1,
        "description": "Build agentic AI with Python, LangChain, and RAG.",
        "salary_min": None,
        "salary_max": None,
        "salary_currency": None,
        "easy_apply_only": 0,
    }
    base.update(overrides)
    return base


# ─── pass-through paths ──────────────────────────────────────────────────
def test_au_remote_passes():
    verdict = evaluate_filter(_job(country="AU", remote=1), PROFILE)
    assert verdict.skip is False


def test_au_onsite_passes():
    """AU has remote_only=true AND onsite_ok=true — both accepted."""
    verdict = evaluate_filter(_job(country="AU", remote=0), PROFILE)
    assert verdict.skip is False


def test_in_remote_passes():
    verdict = evaluate_filter(_job(country="IN", remote=1), PROFILE)
    assert verdict.skip is False


def test_in_onsite_at_faang_passes():
    verdict = evaluate_filter(_job(country="IN", remote=0), PROFILE, company_tier="faang")
    assert verdict.skip is False


def test_in_onsite_at_big_product_indian_passes():
    verdict = evaluate_filter(_job(country="IN", remote=0), PROFILE, company_tier="big_product_indian")
    assert verdict.skip is False


# ─── hard-skip paths ─────────────────────────────────────────────────────
def test_in_onsite_at_random_company_skipped():
    verdict = evaluate_filter(_job(country="IN", remote=0), PROFILE, company_tier="other")
    assert verdict.skip is True
    assert any("onsite_country_IN" in r for r in verdict.reasons)


def test_in_onsite_with_no_tier_skipped():
    verdict = evaluate_filter(_job(country="IN", remote=0), PROFILE, company_tier=None)
    assert verdict.skip is True


def test_other_country_onsite_skipped():
    verdict = evaluate_filter(_job(country="US", remote=0), PROFILE)
    assert verdict.skip is True
    assert any("country_not_targeted" in r for r in verdict.reasons)


def test_other_country_remote_passes():
    """Remote from another country gets a soft pass — let LLM decide."""
    verdict = evaluate_filter(_job(country="US", remote=1), PROFILE)
    assert verdict.skip is False


def test_excluded_title_skipped():
    verdict = evaluate_filter(_job(title="Engineering Manager"), PROFILE)
    assert verdict.skip is True
    assert any("excluded_title" in r for r in verdict.reasons)


def test_hard_no_keyword_skipped():
    verdict = evaluate_filter(
        _job(description="Build a crypto trading bot at our defi startup."), PROFILE,
    )
    assert verdict.skip is True
    assert any("hard_no_keyword" in r for r in verdict.reasons)


def test_missing_must_have_skipped():
    """`python` is a must-have; description doesn't mention it."""
    verdict = evaluate_filter(
        _job(description="Build agents with TypeScript and LangChain."), PROFILE,
    )
    assert verdict.skip is True
    assert any("missing_must_have" in r for r in verdict.reasons)


def test_hard_no_company_skipped():
    verdict = evaluate_filter(_job(company_name="Coditas"), PROFILE)
    assert verdict.skip is True
    assert any("hard_no_company" in r for r in verdict.reasons)


def test_hard_no_company_case_insensitive():
    verdict = evaluate_filter(_job(company_name="coditas"), PROFILE)
    assert verdict.skip is True


def test_easy_apply_only_skipped():
    verdict = evaluate_filter(_job(easy_apply_only=1), PROFILE)
    assert verdict.skip is True
    assert "linkedin_easy_apply_only" in verdict.reasons


# ─── salary floor ────────────────────────────────────────────────────────
def test_salary_below_aud_min_skipped():
    verdict = evaluate_filter(
        _job(country="AU", remote=1, salary_min=80000, salary_currency="AUD"),
        PROFILE,
    )
    assert verdict.skip is True
    assert any("salary_below_min_aud" in r for r in verdict.reasons)


def test_salary_above_aud_min_passes():
    verdict = evaluate_filter(
        _job(country="AU", remote=1, salary_min=120000, salary_currency="AUD"),
        PROFILE,
    )
    assert verdict.skip is False


def test_salary_below_inr_min_skipped():
    verdict = evaluate_filter(
        _job(country="IN", remote=1, salary_min=2000000, salary_currency="INR"),
        PROFILE,
    )
    assert verdict.skip is True


def test_salary_undisclosed_passes():
    """No salary in posting → don't filter on it; LLM will neutral-score."""
    verdict = evaluate_filter(_job(country="AU", remote=1, salary_min=None), PROFILE)
    assert verdict.skip is False


def test_salary_currency_mismatch_no_filter():
    """USD salary on AU job → can't compare; don't filter."""
    verdict = evaluate_filter(
        _job(country="AU", remote=1, salary_min=50000, salary_currency="USD"),
        PROFILE,
    )
    assert verdict.skip is False


# ─── verdict payload ────────────────────────────────────────────────────
def test_verdict_payload_shape():
    verdict = evaluate_filter(_job(company_name="Coditas"), PROFILE)
    payload = verdict.to_score_payload()
    assert payload["decision"] == "skip"
    assert payload["fit_score"] == 0
    assert payload["model"] == "filter"
    assert "filter_reasons" in payload["reasons"]
    assert payload["reasons"]["stage"] == "deterministic_filter"


def test_verdict_with_today_override():
    """Past-visa-expiry note shouldn't trigger a skip on its own (it's a soft warning)."""
    verdict = evaluate_filter(_job(country="AU", remote=1), PROFILE,
                              today=date(2030, 1, 1))
    assert verdict.skip is False
    assert any("au_visa_expired_on_2028-02-28" in r for r in verdict.reasons)
