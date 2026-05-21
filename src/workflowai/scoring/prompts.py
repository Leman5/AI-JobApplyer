"""System rubric + user-message template + Structured Outputs JSON schema for gpt-4o.

Keep the system prompt STABLE — OpenAI auto-caches prefixes ≥1024 tokens. Any churn
in the system prompt invalidates the cache and we pay full input price every call.
The serialized profile lives in the system prompt so the cache covers it.
"""

from __future__ import annotations

import json
from typing import Any

# Output JSON schema (Structured Outputs requires `strict=True` + every property in `required`)
SCORE_SCHEMA: dict[str, Any] = {
    "name": "JobFitScore",
    "strict": True,
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "fit_score": {
                "type": "integer",
                "minimum": 0,
                "maximum": 100,
                "description": "Overall fit on a 0–100 scale. Sum of rubric components, capped at 100.",
            },
            "decision": {
                "type": "string",
                "enum": ["apply", "skip", "review"],
                "description": "apply if fit_score>=70 and no hard zero; skip if <50 or hard zero; review otherwise.",
            },
            "rubric_breakdown": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "title_match": {"type": "integer", "minimum": 0, "maximum": 25,
                                     "description": "Is the job title in target.titles? Exact / synonym / adjacent?"},
                    "skills_overlap": {"type": "integer", "minimum": 0, "maximum": 25,
                                        "description": "How many of candidate.skills.primary/llm appear in the JD?"},
                    "location_policy_fit": {"type": "integer", "minimum": 0, "maximum": 15,
                                             "description": "AU=any-mode full points; IN=remote full points; IN-onsite full only at FAANG/big-product tier."},
                    "seniority": {"type": "integer", "minimum": 0, "maximum": 10,
                                   "description": "Mid/senior alignment with ~4 YOE GenAI experience."},
                    "salary": {"type": "integer", "minimum": 0, "maximum": 10,
                                "description": "Meets candidate floor, or salary undisclosed (5)."},
                    "hard_no_penalty": {"type": "integer", "minimum": 0, "maximum": 15,
                                         "description": "Full 15 if no hard-no signals; lower if soft red flags."},
                    "visa_blocker": {"type": "boolean",
                                      "description": "True ONLY if AU role requires sponsorship past 2028-02 (485 expiry) AND no future sponsorship offered."},
                },
                "required": ["title_match", "skills_overlap", "location_policy_fit",
                             "seniority", "salary", "hard_no_penalty", "visa_blocker"],
            },
            "reasons": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "pros": {"type": "array", "items": {"type": "string"}, "maxItems": 5,
                             "description": "Up to 5 concise reasons this job fits."},
                    "cons": {"type": "array", "items": {"type": "string"}, "maxItems": 5,
                             "description": "Up to 5 concise reasons this job doesn't fit."},
                },
                "required": ["pros", "cons"],
            },
            "matched_skills": {
                "type": "array",
                "items": {"type": "string"},
                "maxItems": 15,
                "description": "Specific candidate skills that appear in the JD.",
            },
        },
        "required": ["fit_score", "decision", "rubric_breakdown", "reasons", "matched_skills"],
    },
}


SYSTEM_RUBRIC = """Score a job posting's fit for ONE candidate (profile below). Output JSON per the JobFitScore schema.

Rubric components (sum; cap at 100):

- title_match (0-25): candidate's target titles or close synonyms (GenAI/LLM/AI Engineer ≈). Adjacent titles (MLOps, AI Solutions Architect) get partial. Penalize Director+/VP/Principal past 5 YOE.

- skills_overlap (0-25): count primary + llm skills appearing in JD. Differentiators for agentic roles: Mastra, CrewAI, AutoGen, LangGraph, MCP, Langfuse. List every match in `matched_skills`.

- location_policy_fit (0-15): STRICT rules:
  · AU country: 15 (any work mode, unless visa blocker)
  · IN + remote=true: 15
  · IN + onsite + COMPANY_TIER in {faang, big_product_global, big_product_indian}: 15
  · IN + onsite + tier OTHER: **0** (hard zero, decision=skip)
  · Other country + remote allowing AU/IN: 10-15
  · Other country + onsite: **0** (hard zero, skip)

- seniority (0-10): candidate is 4 YOE mid-senior IC. 10 for mid/senior IC; 5 for junior (overqual) or principal (underqual by 1-2y); 0 for Director+.

- salary (0-10): meets candidate min → 10. Below min → **0** (hard zero, skip). Undisclosed → 5.

- hard_no_penalty (0-15): start at 15. If user hard-no keyword present (unpaid, commission-only, equity-only, MLM, crypto trading bot) → **0** (hard zero, skip). Subtract 1-3 for soft red flags (vague comp, "rockstar" language, < Series B no traction).

- visa_blocker (bool): TRUE only when AU role explicitly requires citizenship/PR AND start date past 2028-02-28 (candidate's 485 visa expiry). Hard skip when TRUE.

decision rules:
  - "skip" if visa_blocker=TRUE OR any hard zero OR fit_score<50
  - "apply" if fit_score≥70 AND no hard zero AND visa_blocker=FALSE
  - "review" otherwise (50-69)
"""


def build_user_message(job: dict[str, Any], company_tier: str | None) -> str:
    """Render the per-job user message. Kept short to maximize cache hit on the
    system prompt + profile prefix.

    Phase 6: JD truncated to 3,000 chars (down from 6,000). Most JDs put title,
    skills, visa info in the first 2,000 chars; further content rarely changes
    the score. Saves ~750 tokens per scoring call.
    """
    description = (job.get("description") or "").strip()
    if len(description) > 3000:
        description = description[:3000] + " ... [truncated]"

    sal = ""
    if job.get("salary_min") or job.get("salary_max"):
        sal_min = job.get("salary_min") or "?"
        sal_max = job.get("salary_max") or "?"
        sal = f"{sal_min}-{sal_max} {job.get('salary_currency') or ''}".strip()

    return f"""JOB POSTING

Company:      {job.get('company_name') or '?'}
Title:        {job.get('title') or '?'}
Country:      {job.get('country') or 'unknown'}
Location:     {job.get('location') or 'unknown'}
Remote:       {('yes' if job.get('remote') == 1 else 'no' if job.get('remote') == 0 else 'unknown')}
Employment:   {job.get('employment_type') or 'unknown'}
Salary:       {sal or 'undisclosed'}
Source:       {job.get('source') or '?'}
COMPANY_TIER: {company_tier or 'other'}

DESCRIPTION:
{description or '(no description in posting)'}
"""


def build_system_prompt(profile: dict[str, Any]) -> str:
    """Concat rubric + serialized candidate profile (stable JSON, sorted keys).
    Returned string is the entire system message — caching covers all of it."""
    profile_for_llm = _slim_profile(profile)
    return (
        SYSTEM_RUBRIC
        + "\n\nCANDIDATE PROFILE (JSON):\n"
        + json.dumps(profile_for_llm, sort_keys=True, indent=2, ensure_ascii=False)
    )


def _slim_profile(profile: dict[str, Any]) -> dict[str, Any]:
    """Pick only fields the scoring rubric actually reads.

    Phase 6 NOTE on cache hygiene: OpenAI auto-cache requires prompts ≥1024 tokens
    (~4096 chars) to kick in. If we slim profile too aggressively the combined
    rubric+profile prompt drops below threshold and we pay full input price on
    EVERY call — which costs MORE than caching a slightly longer prompt. So we
    keep highlights, work_history, education in the slim version. The tokens
    they add are dwarfed by what cache hits save.
    """
    exp = profile.get("experience", {}) or {}
    return {
        "target": profile.get("target", {}),
        "work_authorization": profile.get("work_authorization", {}),
        "experience": {
            "years_total": exp.get("years_total"),
            "years_ai_specific": exp.get("years_ai_specific"),
            "summary": exp.get("summary"),
            "highlights": exp.get("highlights", []),
            "skills": exp.get("skills", {}),
            "work_history": [
                {k: w[k] for k in ("role", "company", "start", "end") if k in w}
                for w in exp.get("work_history", [])
            ],
        },
        "compensation": {
            "minimum_aud_annual": profile.get("compensation", {}).get("minimum_aud_annual"),
            "minimum_inr_annual": profile.get("compensation", {}).get("minimum_inr_annual"),
        },
        "guardrails": {
            "hard_no_companies": profile.get("guardrails", {}).get("hard_no_companies", []),
        },
    }
