"""Builds the natural-language task prompt for browser-use's Agent.

The single difference between dry-run and live mode is the `submit_clause`. Everything
else — what fields to fill, how to handle unknown questions, when to stop — is identical.
"""

from __future__ import annotations

import json
from typing import Any


def _slim_profile_for_form(profile: dict[str, Any], *, country: str | None) -> dict[str, Any]:
    """Pick only fields needed for form-filling. Picks the right phone (IN vs AU)
    based on the target country."""
    identity = profile.get("identity", {})
    links = identity.get("links", {})
    comp = profile.get("compensation", {})
    work_auth = profile.get("work_authorization", {})
    experience = profile.get("experience", {})

    # Phone: prefer AU number for AU roles, IN otherwise
    phone = identity.get("phone_india", "")
    if country == "AU" and identity.get("phone_australia"):
        phone = identity["phone_australia"]

    # Location string: when applying to AU, use the AU address from the AU resume
    location = identity.get("current_location", "")
    if country == "AU" and identity.get("australia_address"):
        location = identity["australia_address"]

    # Resume path: pick the country-specific one if available
    resume_pdf = links.get("resume_pdf_india", "")
    if country == "AU" and links.get("resume_pdf_australia"):
        resume_pdf = links["resume_pdf_australia"]

    return {
        "full_name": identity.get("full_name", ""),
        "email": identity.get("email", ""),
        "phone": phone,
        "current_location": location,
        "citizenship": identity.get("citizenship", ""),
        "linkedin": links.get("linkedin", ""),
        "github": links.get("github", ""),
        "portfolio": links.get("portfolio", ""),
        "resume_pdf_path": resume_pdf,
        "work_authorization": work_auth,
        "years_of_experience": experience.get("years_total"),
        "years_ai_experience": experience.get("years_ai_specific"),
        "current_role": experience.get("current_role"),
        "experience_summary": experience.get("summary"),
        "experience_highlights": experience.get("highlights", []),
        "skills_primary": experience.get("skills", {}).get("primary", []),
        "skills_llm": experience.get("skills", {}).get("llm", []),
        "skills_secondary": experience.get("skills", {}).get("secondary", []),
        "education": experience.get("education", []),
        "work_history": experience.get("work_history", []),
        "expected_salary": (
            f"AUD {comp.get('expected_aud_annual'):,}" if country == "AU" and comp.get("expected_aud_annual")
            else (f"INR {comp.get('expected_inr_annual'):,}" if comp.get("expected_inr_annual") else "negotiable")
        ),
        "minimum_salary": (
            f"AUD {comp.get('minimum_aud_annual'):,}" if country == "AU" and comp.get("minimum_aud_annual")
            else (f"INR {comp.get('minimum_inr_annual'):,}" if comp.get("minimum_inr_annual") else "negotiable")
        ),
        "notice_period_weeks": comp.get("notice_period_weeks"),
        "earliest_start_date": comp.get("earliest_start_date"),
        "willing_to_relocate": comp.get("willing_to_relocate", False),
        "demographic_decline": {
            k: profile.get("answers", {}).get(k)
            for k in ("ethnicity", "gender", "veteran_status", "disability_status")
            if profile.get("answers", {}).get(k)
        },
        "us_authorization": {
            "authorized_to_work_us": profile.get("answers", {}).get("authorized_to_work_us", False),
            "require_sponsorship_us": profile.get("answers", {}).get("require_sponsorship_us", True),
        },
    }


def build_task(*, job: dict[str, Any], profile: dict[str, Any], mode: str,
                application_id: int) -> str:
    """Return the natural-language task string the Agent will execute.

    Args:
        job: row from `jobs` table (dict-like).
        profile: parsed profile.yaml.
        mode: 'dry_run' or 'live'.
        application_id: the row in `applications` table; surfaced to the agent
            so it knows which app#NN this run corresponds to (used in
            ask_user_question prompts).
    """
    country = job.get("country")
    slim = _slim_profile_for_form(profile, country=country)
    profile_json = json.dumps(slim, indent=2, sort_keys=True, default=str)

    company = job.get("company_name", "(unknown)")
    title = job.get("title", "(unknown)")
    apply_url = job.get("apply_url", "")

    if mode == "dry_run":
        submit_clause = (
            "DO NOT click submit. After filling all required visible fields, "
            "call `save_screenshot(label='final_review')` and stop."
        )
    elif mode == "live":
        submit_clause = (
            "Verify all required fields, then click submit. "
            "Then call `save_screenshot(label='confirmation')`."
        )
    else:
        raise ValueError(f"unknown mode: {mode!r}")

    return f"""Fill the job application form. Run #{application_id} ({mode}).

CANDIDATE PROFILE (use verbatim):
{profile_json}

JOB
  Company: {company}
  Role:    {title}
  URL:     {apply_url}

STEPS
1. Navigate to URL. Click "Apply" if gated.
2. Already authenticated for LinkedIn/Workday/Seek if it asks.
3. Fill required fields from profile. Map: Name→full_name, Email→email, Phone→phone, Resume→upload_resume(selector), Current role→work_history[0], YOE→years_of_experience, Visa→work_authorization, Salary→expected_salary, Notice→notice_period_weeks, Start date→earliest_start_date (map "Immediately" to today). Demographics→demographic_decline values or "Prefer not to say".
4. Free-text questions (why-this-company, project, etc.): write 80-150 words grounded in experience_highlights + skills. ALWAYS call `recall_answer(question='...')` FIRST. If "NOT_FOUND" and profile has no answer, call `ask_user_question(question='...')` and stop.
5. NEVER invent visa, salary, work auth, or YOE. Use profile verbatim.
6. Timed assessment / video / coding test → `ask_user_question(question='Form requires <X>. Skip/manual?')` then stop.
7. CAPTCHA / Turnstile / reCAPTCHA → `ask_user_question(question='CAPTCHA on <URL>')` then stop.
8. {submit_clause}
9. Always call `save_screenshot(label='done')` at the end.

Stay on the company's career page. Do not navigate elsewhere.
"""
