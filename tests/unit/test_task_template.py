"""Tests for the apply task-prompt template — verify the right country-specific
data is injected and the submit_clause flips on mode."""

from __future__ import annotations

import pytest

from workflowai.apply.task_template import _slim_profile_for_form, build_task

PROFILE = {
    "identity": {
        "full_name": "Leman Kirme",
        "email": "test@example.com",
        "phone_india": "+91-7020093658",
        "phone_australia": "+61-411-387-535",
        "current_location": "India",
        "australia_address": "Sydney, AU",
        "citizenship": "Indian",
        "links": {
            "linkedin": "https://linkedin.com/in/leman-kirme/",
            "github": "https://github.com/Leman5/",
            "resume_pdf_india": "data/resumes/AI Leman india.pdf",
            "resume_pdf_australia": "data/resumes/AI Leman AU.pdf",
        },
    },
    "work_authorization": {
        "australia": {"right_to_work": True, "requires_sponsorship": False,
                       "visa_expiry": "2028-02-28"},
        "india": {"right_to_work": True, "requires_sponsorship": False},
    },
    "experience": {
        "years_total": 4,
        "years_ai_specific": 4,
        "current_role": "AI Engineer @ Coditas",
        "summary": "AI engineer summary.",
        "highlights": ["MetricStream chatbot"],
        "skills": {
            "primary": ["Python"],
            "llm": ["GPT-4o"],
            "secondary": ["FastAPI"],
        },
        "work_history": [
            {"role": "AI Engineer", "company": "Coditas", "start": "2025-09", "end": "Present"},
        ],
    },
    "compensation": {
        "expected_aud_annual": 110000,
        "minimum_aud_annual": 100000,
        "expected_inr_annual": 3500000,
        "minimum_inr_annual": 2700000,
        "notice_period_weeks": 2,
        "earliest_start_date": "Immediately",
        "willing_to_relocate": True,
    },
    "answers": {
        "ethnicity": "decline_to_state",
        "authorized_to_work_us": False,
        "require_sponsorship_us": True,
    },
}

JOB_AU = {
    "id": 1,
    "company_name": "Atlassian",
    "title": "AI Engineer",
    "country": "AU",
    "apply_url": "https://atlassian.com/careers/123",
    "description": "Build AI tools.",
}

JOB_IN = {
    "id": 2,
    "company_name": "Razorpay",
    "title": "ML Engineer",
    "country": "IN",
    "apply_url": "https://jobs.razorpay.com/456",
    "description": "Build ML systems.",
}


# ─── _slim_profile_for_form ──────────────────────────────────────────────
def test_slim_picks_au_phone_for_au_jobs():
    slim = _slim_profile_for_form(PROFILE, country="AU")
    assert slim["phone"] == "+61-411-387-535"
    assert slim["current_location"] == "Sydney, AU"
    assert "AU" in slim["resume_pdf_path"] or "australia" in slim["resume_pdf_path"].lower()


def test_slim_picks_in_phone_for_in_jobs():
    slim = _slim_profile_for_form(PROFILE, country="IN")
    assert slim["phone"] == "+91-7020093658"
    assert slim["current_location"] == "India"
    assert "india" in slim["resume_pdf_path"].lower()


def test_slim_picks_au_salary_for_au_jobs():
    slim = _slim_profile_for_form(PROFILE, country="AU")
    assert "AUD" in slim["expected_salary"]
    assert "110,000" in slim["expected_salary"]


def test_slim_picks_inr_salary_for_in_jobs():
    slim = _slim_profile_for_form(PROFILE, country="IN")
    assert "INR" in slim["expected_salary"]
    assert "3,500,000" in slim["expected_salary"]


def test_slim_includes_demographic_decline():
    slim = _slim_profile_for_form(PROFILE, country="AU")
    assert slim["demographic_decline"]["ethnicity"] == "decline_to_state"


# ─── build_task ──────────────────────────────────────────────────────────
def test_build_task_dry_run_includes_do_not_submit():
    task = build_task(job=JOB_AU, profile=PROFILE, mode="dry_run", application_id=42)
    # Phase 6: compressed submit_clause wording. Still says DO NOT submit.
    assert "DO NOT click submit" in task
    assert "final_review" in task
    assert "Run #42" in task


def test_build_task_live_includes_submit_instruction():
    task = build_task(job=JOB_AU, profile=PROFILE, mode="live", application_id=7)
    # Phase 6 compressed live clause: "Verify all required fields, then click submit."
    assert "click submit" in task
    assert "DO NOT click submit" not in task
    assert "confirmation" in task


def test_build_task_rejects_unknown_mode():
    with pytest.raises(ValueError):
        build_task(job=JOB_AU, profile=PROFILE, mode="garbage", application_id=1)


def test_build_task_includes_job_url_and_company():
    task = build_task(job=JOB_AU, profile=PROFILE, mode="dry_run", application_id=1)
    assert "Atlassian" in task
    assert "AI Engineer" in task
    assert JOB_AU["apply_url"] in task


def test_build_task_uses_country_specific_resume():
    task_au = build_task(job=JOB_AU, profile=PROFILE, mode="dry_run", application_id=1)
    task_in = build_task(job=JOB_IN, profile=PROFILE, mode="dry_run", application_id=1)
    assert "AI Leman AU.pdf" in task_au
    assert "AI Leman india.pdf" in task_in


def test_build_task_instructs_recall_first():
    task = build_task(job=JOB_AU, profile=PROFILE, mode="dry_run", application_id=1)
    # Critical instruction — must come before ask_user_question to save round-trips
    assert "recall_answer" in task
    assert "ALWAYS call `recall_answer" in task
