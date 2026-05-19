"""Turn RawJob (whatever the source produced) into a canonical dict ready for SQLite.

Two main jobs:
  1. Compute `canonical_hash` for dedup.
  2. Best-effort parse `country` and `remote` from location text when the source
     didn't already populate them. We're conservative — better to leave NULL than
     to guess wrong (scoring downstream will hard-skip jobs with unknown location
     against our target countries).
"""

from __future__ import annotations

import re
from typing import Any

from workflowai.discovery.base import RawJob
from workflowai.utils.hashing import canonical_job_hash

# ─── country / remote heuristics ─────────────────────────────────────────

_REMOTE_PATTERNS = re.compile(
    r"\b(remote|fully remote|work from home|wfh|distributed|anywhere)\b",
    re.IGNORECASE,
)
_HYBRID_PATTERNS = re.compile(r"\b(hybrid|onsite|in[- ]office|on[- ]site)\b", re.IGNORECASE)

# Country detection — substring match on location text.
# Order matters: more specific entries first.
_COUNTRY_MAP: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(australia|sydney|melbourne|brisbane|perth|canberra|adelaide|hobart|aus\b|au\b)\b", re.I), "AU"),
    (re.compile(r"\b(india|bangalore|bengaluru|hyderabad|mumbai|delhi|pune|gurgaon|gurugram|noida|chennai|kolkata)\b", re.I), "IN"),
    (re.compile(r"\b(united states|usa|u\.s\.a|u\.s\.|\bus\b|new york|san francisco|sf bay|seattle|austin|boston|chicago|texas|california)\b", re.I), "US"),
    (re.compile(r"\b(united kingdom|uk\b|london|manchester|edinburgh)\b", re.I), "GB"),
    (re.compile(r"\b(canada|toronto|vancouver|montreal|ottawa)\b", re.I), "CA"),
    (re.compile(r"\b(germany|berlin|munich|hamburg)\b", re.I), "DE"),
    (re.compile(r"\b(france|paris)\b", re.I), "FR"),
    (re.compile(r"\b(netherlands|amsterdam)\b", re.I), "NL"),
    (re.compile(r"\b(singapore|sg\b)\b", re.I), "SG"),
    (re.compile(r"\b(new zealand|nz\b|auckland|wellington)\b", re.I), "NZ"),
]


def infer_remote(location_text: str, description_text: str = "") -> bool | None:
    """Return True if remote, False if explicitly onsite/hybrid-no-remote, None if unclear."""
    haystack = f"{location_text} {description_text[:500]}"  # peek at JD opener
    if _REMOTE_PATTERNS.search(haystack):
        return True
    if _HYBRID_PATTERNS.search(haystack):
        return False
    return None


def infer_country(location_text: str) -> str | None:
    """ISO-2 country code or None."""
    if not location_text:
        return None
    for pattern, code in _COUNTRY_MAP:
        if pattern.search(location_text):
            return code
    return None


def normalize_to_canonical(raw: RawJob) -> dict[str, Any]:
    """RawJob → kwargs ready for JobDAO.insert(). Caller passes ``company_id`` separately
    if they have it; the normalizer doesn't touch the companies table."""
    country = raw.country or infer_country(raw.location_text)
    remote = raw.remote if raw.remote is not None else infer_remote(raw.location_text, raw.description)

    return {
        "source": raw.source,
        "source_job_id": raw.source_job_id,
        "company_name": raw.company_name.strip(),
        "title": raw.title.strip(),
        "location": raw.location_text.strip() or None,
        "country": country,
        "remote": 1 if remote is True else (0 if remote is False else None),
        "employment_type": raw.employment_type,
        "salary_min": raw.salary_min,
        "salary_max": raw.salary_max,
        "salary_currency": raw.salary_currency,
        "description": raw.description.strip() or None,
        "description_html": raw.description_html or None,
        "apply_url": raw.apply_url.strip(),
        "easy_apply_only": 1 if raw.easy_apply_only else 0,
        "posted_at": raw.posted_at,
        "canonical_hash": canonical_job_hash(
            company=raw.company_name,
            title=raw.title,
            apply_url=raw.apply_url,
        ),
        "raw_json": raw.raw,
    }
