"""Phase 6 unit tests:
  - Section A: apply_cmd picks approved_after_review apps for live re-run
  - Section B: linkedin_discover_cmd early-exits when disabled
  - Section D: two-stage scoring escalates only on borderline scores
  - Section F: response classifier domain pre-filter skips unknown senders

Each test is independent and uses mocks; no network I/O.
"""

from __future__ import annotations

import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from workflowai.db.dao import ApplicationDAO, JobDAO


# ─── Section A ───────────────────────────────────────────────────────────
def _make_job(db, source_job_id="1", company="Stripe", title="AI Engineer"):
    return JobDAO.insert(
        db,
        source="greenhouse",
        source_job_id=source_job_id,
        company_name=company,
        title=title,
        apply_url=f"https://x.com/{source_job_id}",
        canonical_hash=f"hash_{source_job_id}",
    )


def test_pick_approved_for_live_rerun_includes_only_approved(db):
    from workflowai.pipelines.apply_cmd import _pick_approved_for_live_rerun

    j = _make_job(db)
    j2 = _make_job(db, source_job_id="2", company="Anthropic")

    a1 = ApplicationDAO.create(db, job_id=j, mode="dry_run")
    a2 = ApplicationDAO.create(db, job_id=j2, mode="dry_run")
    ApplicationDAO.update(db, a1, status="approved_after_review")
    ApplicationDAO.update(db, a2, status="filled_pending_review")    # NOT approved

    rows = _pick_approved_for_live_rerun(db)
    ids = [r["application_id"] for r in rows]
    assert a1 in ids
    assert a2 not in ids


def test_pick_approved_for_live_rerun_empty_when_none(db):
    from workflowai.pipelines.apply_cmd import _pick_approved_for_live_rerun

    j = _make_job(db)
    a = ApplicationDAO.create(db, job_id=j, mode="dry_run")
    ApplicationDAO.update(db, a, status="filled_pending_review")

    assert _pick_approved_for_live_rerun(db) == []


def test_pick_approved_returns_job_metadata(db):
    """Caller uses title + company_name for log messages — make sure they're in the row."""
    from workflowai.pipelines.apply_cmd import _pick_approved_for_live_rerun

    j = _make_job(db, company="Stripe", title="ML Engineer, Payments")
    a = ApplicationDAO.create(db, job_id=j, mode="dry_run")
    ApplicationDAO.update(db, a, status="approved_after_review")

    rows = _pick_approved_for_live_rerun(db)
    assert len(rows) == 1
    assert rows[0]["company_name"] == "Stripe"
    assert rows[0]["title"] == "ML Engineer, Payments"
    assert rows[0]["job_id"] == j
    assert rows[0]["application_id"] == a


# ─── Section B ───────────────────────────────────────────────────────────
def test_linkedin_off_switch_default(monkeypatch):
    """linkedin_enabled defaults to False — confirm Settings reflects that."""
    monkeypatch.delenv("WORKFLOWAI_LINKEDIN_ENABLED", raising=False)
    from workflowai.config import Settings
    s = Settings()
    assert s.linkedin_enabled is False


def test_linkedin_on_via_env(monkeypatch):
    monkeypatch.setenv("WORKFLOWAI_LINKEDIN_ENABLED", "true")
    from workflowai.config import Settings
    s = Settings()
    assert s.linkedin_enabled is True


def test_linkedin_discover_cmd_early_exits_when_disabled(monkeypatch, capsys):
    """When linkedin_enabled=False, the CLI should print a message and return 0
    WITHOUT invoking run_linkedin_discovery (which would launch a browser)."""
    monkeypatch.delenv("WORKFLOWAI_LINKEDIN_ENABLED", raising=False)
    from workflowai.config import get_settings
    get_settings.cache_clear()                                # force re-read

    called = {"yes": False}

    async def _bomb(**_kw):
        called["yes"] = True

    monkeypatch.setattr(
        "workflowai.pipelines.linkedin_discover_cmd.run_linkedin_discovery", _bomb,
    )

    from workflowai.pipelines.linkedin_discover_cmd import main
    rc = main([])
    assert rc == 0
    assert called["yes"] is False
    out = capsys.readouterr().out
    assert "disabled" in out.lower()


# ─── Section D ───────────────────────────────────────────────────────────
def _mock_openai_with_score(fit_score: int, decision: str):
    """Return a MagicMock AsyncOpenAI that yields a specific (fit_score, decision)
    via Structured Outputs."""
    payload = {
        "fit_score": fit_score,
        "decision": decision,
        "rubric_breakdown": {
            "title_match": 0, "skills_overlap": 0, "location_policy_fit": 0,
            "seniority": 0, "salary": 0, "hard_no_penalty": 0, "visa_blocker": False,
        },
        "reasons": {"pros": [], "cons": []},
        "matched_skills": [],
    }
    mock_resp = SimpleNamespace(
        choices=[SimpleNamespace(
            message=SimpleNamespace(content=json.dumps(payload)),
            finish_reason="stop",
        )],
        usage=SimpleNamespace(
            prompt_tokens=1500, completion_tokens=200, total_tokens=1700,
            prompt_tokens_details=SimpleNamespace(cached_tokens=1200),
        ),
    )
    client = MagicMock()
    client.chat = MagicMock()
    client.chat.completions = MagicMock()
    client.chat.completions.create = AsyncMock(return_value=mock_resp)
    return client


@pytest.mark.asyncio
async def test_two_stage_trusts_mini_below_borderline_min():
    """Mini score < borderline_min → trust mini, no escalation to gpt-4o."""
    from workflowai.scoring.scorer import score_job_two_stage

    client = _mock_openai_with_score(fit_score=30, decision="skip")
    PROFILE = {"target": {"titles": []}, "experience": {"skills": {}}, "work_authorization": {},
               "compensation": {}, "guardrails": {}}
    JOB = {"id": 1, "company_name": "X", "title": "AI Eng", "country": "AU",
           "description": "Python LangChain"}
    r = await score_job_two_stage(client, JOB, PROFILE, "ai_native",
                                    borderline_min=40, borderline_max=85)
    # Only ONE API call should have happened (the mini pass)
    assert client.chat.completions.create.call_count == 1
    assert r.fit_score == 30


@pytest.mark.asyncio
async def test_two_stage_trusts_mini_above_borderline_max():
    """Mini score > borderline_max → trust mini, no escalation."""
    from workflowai.scoring.scorer import score_job_two_stage

    client = _mock_openai_with_score(fit_score=92, decision="apply")
    PROFILE = {"target": {"titles": []}, "experience": {"skills": {}}, "work_authorization": {},
               "compensation": {}, "guardrails": {}}
    JOB = {"id": 1, "company_name": "X", "title": "AI Eng", "country": "AU",
           "description": "Python LangChain"}
    r = await score_job_two_stage(client, JOB, PROFILE, "ai_native",
                                    borderline_min=40, borderline_max=85)
    assert client.chat.completions.create.call_count == 1
    assert r.fit_score == 92


@pytest.mark.asyncio
async def test_two_stage_escalates_on_borderline():
    """Mini score in [borderline_min, borderline_max] → call BOTH mini + gpt-4o."""
    from workflowai.scoring.scorer import score_job_two_stage

    # First call (mini) returns 60 (borderline), second call (gpt-4o) returns 75
    client = MagicMock()
    client.chat = MagicMock()
    client.chat.completions = MagicMock()

    def _build_resp(fit):
        payload = {
            "fit_score": fit, "decision": "review" if fit < 70 else "apply",
            "rubric_breakdown": {"title_match": 0, "skills_overlap": 0,
                                  "location_policy_fit": 0, "seniority": 0,
                                  "salary": 0, "hard_no_penalty": 0,
                                  "visa_blocker": False},
            "reasons": {"pros": [], "cons": []},
            "matched_skills": [],
        }
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(payload)),
                                       finish_reason="stop")],
            usage=SimpleNamespace(prompt_tokens=1500, completion_tokens=200,
                                    total_tokens=1700,
                                    prompt_tokens_details=SimpleNamespace(cached_tokens=1200)),
        )

    client.chat.completions.create = AsyncMock(side_effect=[_build_resp(60), _build_resp(75)])

    PROFILE = {"target": {"titles": []}, "experience": {"skills": {}}, "work_authorization": {},
               "compensation": {}, "guardrails": {}}
    JOB = {"id": 1, "company_name": "X", "title": "AI Eng", "country": "AU",
           "description": "Python"}
    r = await score_job_two_stage(client, JOB, PROFILE, "ai_native",
                                    borderline_min=40, borderline_max=85)
    assert client.chat.completions.create.call_count == 2     # BOTH calls happened
    assert r.fit_score == 75                                   # escalation value won
    # Token accumulation rolled up: ~2x the per-call tokens
    assert r.prompt_tokens == 3000
    # Mini's record is preserved in payload for transparency
    assert r.payload.get("two_stage", {}).get("mini_score") == 60


# ─── Section F ───────────────────────────────────────────────────────────
def test_domain_filter_allows_ats_hosts():
    from workflowai.utils.domains import is_potentially_job_related

    # ATS allowlist hits regardless of applied companies
    assert is_potentially_job_related(
        "recruiter@boards.greenhouse.io", applied_company_names=[],
    )
    assert is_potentially_job_related(
        "hire@jobs.lever.co", applied_company_names=[],
    )
    assert is_potentially_job_related(
        "noreply@myworkdayjobs.com", applied_company_names=[],
    )


def test_domain_filter_allows_applied_company():
    from workflowai.utils.domains import is_potentially_job_related

    # 'Stripe' → stripe.com guess
    assert is_potentially_job_related(
        "recruiter@stripe.com", applied_company_names=["Stripe"],
    )
    # Sub-domain of the candidate
    assert is_potentially_job_related(
        "talent@careers.stripe.com", applied_company_names=["Stripe"],
    )


def test_domain_filter_blocks_unrelated():
    from workflowai.utils.domains import is_potentially_job_related

    # Random newsletter — not applied to "Substack"
    assert not is_potentially_job_related(
        "newsletter@substack.com", applied_company_names=["Stripe", "Anthropic"],
    )
    # Personal email — not in any allowlist
    assert not is_potentially_job_related(
        "friend@gmail.com", applied_company_names=["Stripe"],
    )


def test_domain_filter_handles_rfc822_format():
    from workflowai.utils.domains import is_potentially_job_related, extract_domain

    # 'Name <addr@domain>' format
    assert extract_domain("Stripe Recruiting <talent@stripe.com>") == "stripe.com"
    assert is_potentially_job_related(
        "Stripe Recruiting <talent@stripe.com>",
        applied_company_names=["Stripe"],
    )


def test_domain_filter_handles_empty_inputs():
    from workflowai.utils.domains import is_potentially_job_related, extract_domain

    assert extract_domain("") is None
    assert extract_domain("not_an_email") is None
    assert not is_potentially_job_related("", applied_company_names=["Stripe"])
    assert not is_potentially_job_related("anything@example.com", applied_company_names=[])


def test_company_to_domain_strips_suffix_words():
    from workflowai.utils.domains import candidate_domains_for_company

    domains = candidate_domains_for_company("Anthropic, PBC.")
    assert "anthropic.com" in domains
    domains2 = candidate_domains_for_company("Tata Consultancy Services")
    assert "tataconsultancyservices.com" in domains2
    assert "tata.com" in domains2     # first-word fallback for multi-word names
