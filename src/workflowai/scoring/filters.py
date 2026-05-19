"""Stage 1 of the scoring funnel: cheap, deterministic regex/string checks.

If a filter rule triggers a hard skip, we never call the LLM for that job. Saves
~70% of token spend on jobs that obviously don't fit. For survivors we hand off to
`scorer.py` which does the nuanced 0-100 ranking via gpt-4o.

We DO write a `scores` row for filtered-out jobs with `model='filter'` and
`decision='skip'` so the dashboard can show the funnel and so we don't re-evaluate
the same job again.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date
from typing import Any


@dataclass
class FilterVerdict:
    """Returned by `evaluate_filter`. If `skip=True`, the job is dropped without LLM scoring."""
    skip: bool
    reasons: list[str] = field(default_factory=list)

    def to_score_payload(self) -> dict[str, Any]:
        """Shape suitable for ScoreDAO.insert when skip=True."""
        return {
            "fit_score": 0,
            "decision": "skip",
            "reasons": {"filter_reasons": self.reasons, "stage": "deterministic_filter"},
            "model": "filter",
        }


def _build_word_pattern(words: list[str]) -> re.Pattern[str]:
    """Lowercased whole-word OR pattern. Escapes regex special chars in each word."""
    if not words:
        # Won't match anything — sentinel pattern
        return re.compile(r"(?!x)x")
    parts = [re.escape(w.lower()) for w in words]
    return re.compile(r"\b(" + "|".join(parts) + r")\b", re.IGNORECASE)


def _haystack(job: sqlite3.Row | dict) -> str:
    """Lowercased text we scan keywords against. Combines title + description."""
    title = (job["title"] or "") if not isinstance(job, dict) else job.get("title", "")
    desc = (job["description"] or "") if not isinstance(job, dict) else job.get("description", "")
    return f"{title}\n{desc}".lower()


def evaluate_filter(
    job: sqlite3.Row | dict,
    profile: dict[str, Any],
    *,
    company_tier: str | None = None,
    today: date | None = None,
) -> FilterVerdict:
    """Apply every cheap rule. Return the first set of reasons to skip, or skip=False.

    Args:
        job: row from `jobs` table (or dict with same keys).
        profile: parsed profile.yaml.
        company_tier: from `companies.tier` for the job's company (or None if unknown).
        today: optional override for date-based checks (testability).
    """
    target = profile.get("target", {})
    guardrails = profile.get("guardrails", {})
    work_auth = profile.get("work_authorization", {})
    comp = profile.get("compensation", {})
    today = today or date.today()
    reasons: list[str] = []

    title = (job["title"] or "").strip() if not isinstance(job, dict) else (job.get("title") or "").strip()
    company_name = (job["company_name"] or "").strip() if not isinstance(job, dict) else (job.get("company_name") or "").strip()
    country = job["country"] if not isinstance(job, dict) else job.get("country")
    remote = job["remote"] if not isinstance(job, dict) else job.get("remote")
    salary_min = job["salary_min"] if not isinstance(job, dict) else job.get("salary_min")
    salary_currency = (job["salary_currency"] if not isinstance(job, dict) else job.get("salary_currency")) or ""
    easy_apply_only = job["easy_apply_only"] if not isinstance(job, dict) else job.get("easy_apply_only", 0)

    # ─── 1. easy-apply-only LinkedIn jobs are skipped in v1 ──────────────────
    if easy_apply_only:
        return FilterVerdict(skip=True, reasons=["linkedin_easy_apply_only"])

    # ─── 2. hard-no companies ────────────────────────────────────────────────
    hard_no_companies = {c.lower() for c in guardrails.get("hard_no_companies", [])}
    if company_name.lower() in hard_no_companies:
        return FilterVerdict(skip=True, reasons=[f"hard_no_company:{company_name}"])

    # ─── 3. title in exclude list ────────────────────────────────────────────
    exclude_titles = target.get("exclude_titles") or []
    if exclude_titles:
        excl_pat = _build_word_pattern(exclude_titles)
        if excl_pat.search(title):
            return FilterVerdict(skip=True, reasons=[f"excluded_title:{excl_pat.search(title).group(0)}"])

    # ─── 4. hard-no keywords in title or description ─────────────────────────
    hard_no_kw = target.get("hard_no_keywords") or []
    if hard_no_kw:
        kw_pat = _build_word_pattern(hard_no_kw)
        match = kw_pat.search(_haystack(job))
        if match:
            return FilterVerdict(skip=True, reasons=[f"hard_no_keyword:{match.group(0)}"])

    # ─── 5. must-have keywords (every entry must appear) ─────────────────────
    must_have = target.get("must_have_keywords") or []
    if must_have:
        hs = _haystack(job)
        missing = [kw for kw in must_have if kw.lower() not in hs]
        if missing:
            return FilterVerdict(skip=True, reasons=[f"missing_must_have:{','.join(missing)}"])

    # ─── 6. location / remote / country / tier rules ─────────────────────────
    target_locs = target.get("locations") or []
    # Build per-country config
    country_rules: dict[str, dict[str, Any]] = {l["country"]: l for l in target_locs}

    if country not in country_rules:
        # Unknown country or one we don't target. If job is remote AND we accept remote, allow.
        # Otherwise hard-skip.
        if remote == 1:
            # Any remote job from any country is potentially fine — let LLM decide based on
            # whether the listing's remote-from-where allows AU/IN candidates.
            reasons.append(f"unknown_country_but_remote:{country}")
        else:
            return FilterVerdict(skip=True, reasons=[f"country_not_targeted:{country}"])
    else:
        rule = country_rules[country]
        onsite_ok = bool(rule.get("onsite_ok", False))
        remote_only = bool(rule.get("remote_only", False))
        tier_exceptions = set(rule.get("onsite_exception_for_tiers") or [])

        if remote == 1:
            # Remote job in a targeted country → accept (remote always OK per user setup)
            pass
        elif remote == 0:
            # Explicitly onsite. Need onsite_ok=true, OR company tier in exceptions.
            if onsite_ok and not remote_only:
                # remote_only=false + onsite_ok=true → onsite is fine
                pass
            elif onsite_ok and remote_only:
                # User wants remote-preferred but accepts onsite (AU case).
                # Accept; the LLM scorer can rank these lower than truly remote.
                pass
            elif company_tier and company_tier in tier_exceptions:
                pass                                # IN onsite at FAANG / big-product is OK
            else:
                return FilterVerdict(
                    skip=True,
                    reasons=[f"onsite_country_{country}_tier_{company_tier or 'none'}_no_exception"],
                )
        else:
            # remote = NULL (unknown). Don't filter — let LLM decide from description.
            reasons.append(f"remote_unknown_{country}")

    # ─── 7. AU visa expiry vs earliest_start_date ───────────────────────────
    if country == "AU":
        au_auth = work_auth.get("australia") or {}
        visa_expiry_str = au_auth.get("visa_expiry")
        requires_sponsorship_after = au_auth.get("requires_sponsorship", True)
        if visa_expiry_str and requires_sponsorship_after is False:
            try:
                visa_expiry = date.fromisoformat(str(visa_expiry_str))
                # Conservative: if today is already past visa expiry, treat as needing sponsorship
                if today > visa_expiry:
                    # User would need sponsorship from now on; surface as a soft warning, let LLM see
                    reasons.append(f"au_visa_expired_on_{visa_expiry}")
            except (ValueError, TypeError):
                pass

    # ─── 8. salary floor — only enforce if both posting salary and our currency match ────
    if salary_min and salary_currency:
        cur = salary_currency.upper()
        if cur == "AUD" and comp.get("minimum_aud_annual"):
            if salary_min < comp["minimum_aud_annual"]:
                return FilterVerdict(skip=True, reasons=[f"salary_below_min_aud:{salary_min}<{comp['minimum_aud_annual']}"])
        elif cur == "INR" and comp.get("minimum_inr_annual"):
            if salary_min < comp["minimum_inr_annual"]:
                return FilterVerdict(skip=True, reasons=[f"salary_below_min_inr:{salary_min}<{comp['minimum_inr_annual']}"])

    # Passed all filters — let the LLM evaluate nuanced fit
    return FilterVerdict(skip=False, reasons=reasons)
