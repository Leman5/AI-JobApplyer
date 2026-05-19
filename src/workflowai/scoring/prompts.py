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


SYSTEM_RUBRIC = """You are a job-fit scoring assistant for a single candidate. You will be given:
1. The CANDIDATE PROFILE (skills, target roles, locations, visa, hard constraints).
2. A JOB POSTING.

Score the fit on a 0-100 scale by adding these rubric components (max in parens):

- Title match (25): Is the posting title in the candidate's target list (or a close
  synonym like "GenAI Engineer" ≈ "LLM Engineer" ≈ "AI Engineer")? Adjacent titles
  (e.g. "MLOps Engineer", "AI Solutions Architect") get partial credit. Penalize roles
  one level above the candidate's track (e.g. "Director", "VP", "Principal" past ~5
  YOE).

- Skills overlap (25): Award based on how many of the candidate's primary + llm
  skills appear in the JD. The candidate's primary set is the most weighted —
  Python, LangChain, LangGraph, RAG, Agentic AI, OpenAI/Azure OpenAI/Bedrock. Mastra,
  CrewAI, AutoGen, LangGraph, MCP, Langfuse are strong differentiators for agentic
  roles. List every matched skill in `matched_skills`.

- Location/policy fit (15): Apply these rules STRICTLY:
    - AU role (country=AU): full 15 regardless of work mode (remote/hybrid/onsite),
      provided no visa blocker.
    - IN role + remote=true: full 15.
    - IN role + remote=false + COMPANY_TIER in {faang, big_product_global,
      big_product_indian}: full 15.
    - IN role + remote=false + COMPANY_TIER NOT in that set: 0 (this is a hard zero
      and forces decision='skip').
    - Other country + remote=true + listing allows AU/IN-based candidates: 10-15.
    - Other country + remote=false: 0 (hard zero, skip).

- Seniority (10): The candidate has ~4 years AI/ML experience (Mid → Senior IC).
  Match-on-band: 10 for mid/senior IC; 5 for junior (overqualified) or principal
  (under-qualified by 1-2 YOE); 0 for Director+.

- Salary (10):
    - If posting includes salary AND meets candidate's minimum: 10.
    - If posting includes salary BUT below minimum: 0 (treat as hard zero; skip).
    - If salary undisclosed: 5 (neutral).

- Hard-no penalty (15): Start at 15 and subtract for soft red flags.
    - If hard-no keyword appears (defense, gambling are NOT in user's hard-no list;
      MLM/unpaid/commission-only/equity-only/crypto trading bot ARE) → 0 hard zero,
      skip. The deterministic filter usually catches these but double-check.
    - Soft red flags (unclear compensation, vague responsibilities, "rockstar" language,
      heavy stock-vested compensation, < Series B startup with no public traction):
      subtract 1-3 each.

- Visa blocker (boolean, no score): Set TRUE only if the AU role explicitly requires
  Australian citizenship/PR and CANNOT sponsor, AND start date is past 2028-02-28
  (candidate's 485 graduate visa expiry). Otherwise FALSE. visa_blocker=TRUE is a
  hard skip regardless of fit_score.

DECISION rules:
- decision = "skip" if visa_blocker=TRUE, OR any hard zero (location_policy_fit=0,
  salary=0 because below minimum, hard_no_penalty=0), OR fit_score < 50.
- decision = "apply" if fit_score >= 70 AND no hard zero AND visa_blocker=FALSE.
- decision = "review" otherwise (50-69).

Output STRICTLY in the JobFitScore JSON schema. Don't add commentary outside it.
"""


def build_user_message(job: dict[str, Any], company_tier: str | None) -> str:
    """Render the per-job user message. Kept short to maximize cache hit on the
    system prompt + profile prefix.

    Description is truncated to ~6k chars (we trade some recall for cost control;
    most JDs have their key signals in the first 2-3k chars).
    """
    description = (job.get("description") or "").strip()
    if len(description) > 6000:
        description = description[:6000] + " ... [truncated]"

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
    """Pick only the fields the scorer needs. Drops contact info / cover letter
    templates / publications — keeps the prompt stable across profile edits to
    contact info that shouldn't invalidate the cache."""
    return {
        "target": profile.get("target", {}),
        "work_authorization": profile.get("work_authorization", {}),
        "experience": {
            "years_total": profile.get("experience", {}).get("years_total"),
            "years_ai_specific": profile.get("experience", {}).get("years_ai_specific"),
            "summary": profile.get("experience", {}).get("summary"),
            "highlights": profile.get("experience", {}).get("highlights", []),
            "skills": profile.get("experience", {}).get("skills", {}),
            "work_history": [
                {k: w[k] for k in ("role", "company", "start", "end") if k in w}
                for w in profile.get("experience", {}).get("work_history", [])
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
