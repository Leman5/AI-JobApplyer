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
            "DO NOT click the final submit button. After filling all required and visible fields, "
            "call `save_screenshot(label='final_review')` and then stop. The user will review "
            "via Telegram before the application is actually submitted."
        )
    elif mode == "live":
        submit_clause = (
            "After verifying every required field is filled correctly, click the submit button. "
            "Then call `save_screenshot(label='confirmation')` capturing the confirmation page."
        )
    else:
        raise ValueError(f"unknown mode: {mode!r}")

    return f"""You are filling out a job application form for the candidate. This is run #{application_id} ({mode} mode).

CANDIDATE PROFILE (use these answers VERBATIM where the form asks for them):
{profile_json}

JOB:
  Company: {company}
  Role:    {title}
  URL:     {apply_url}

INSTRUCTIONS:
1. Navigate to the URL.
2. Click "Apply" / "Apply now" / "I'm interested" if the form is gated behind a button.
3. If the site asks you to log in, the browser already has an authenticated session for major
   ATS hosts (LinkedIn, Workday, Seek). Proceed.
4. Fill every required field using the candidate profile above. Map intelligently:
   - "Full Name" → full_name
   - "Email"     → email
   - "Phone"     → phone (we've already picked the country-appropriate one)
   - "Resume / CV upload" → call `upload_resume(selector='...')` with the file input selector
   - "Current company" → first entry of work_history
   - "Years of experience" → years_of_experience
   - "Visa status / right to work" → work_authorization
   - "Expected / desired salary" → expected_salary
   - "Notice period" → notice_period_weeks
   - "Earliest start date" → earliest_start_date. If the form asks for a date and the value is
     'Immediately', use today's date.
   - Demographic questions → respond 'Prefer not to say' or use the demographic_decline values.
5. For free-text questions ("why this company", "describe a project", "what excites you about
   this role"), write 80-150 word answers grounded in experience_highlights and the candidate's
   skills. Match tone to the JD (technical depth for technical roles, mission language for
   mission-driven companies).
6. BEFORE asking the user, ALWAYS call `recall_answer(question='...')` first to check the
   question bank. Many free-text questions have already been answered.
7. If `recall_answer` returns "NOT_FOUND" for a question whose answer cannot be derived from the
   profile, call `ask_user_question(question='...')` with the exact question text — this pauses
   the run, pings the user via Telegram, and they will reply.
8. NEVER invent visa status, salary, work authorization, or years of experience. Use the
   profile verbatim.
9. Do NOT submit timed assessments, video questions, or coding tests — call
   `ask_user_question(question='Form requires <X assessment/video/coding test>. Skip or do manually?')`
   and stop.
10. If you encounter a CAPTCHA / Cloudflare Turnstile / reCAPTCHA, call
    `ask_user_question(question='CAPTCHA detected on <URL>. Need human to solve.')` and stop.
11. {submit_clause}
12. Call `save_screenshot(label='done')` at the very end, regardless of outcome.

DO NOT navigate to any URL outside the application form. Stay on this company's career page.
"""
