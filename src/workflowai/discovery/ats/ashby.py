"""Ashby Public Job Posting API. No auth.

Endpoint: GET https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true

Response:
  {"apiVersion": "1", "jobs": [
      {"id": "...", "title": "...", "jobUrl": "https://jobs.ashbyhq.com/.../...",
       "applyUrl": "https://jobs.ashbyhq.com/.../...",
       "departmentName": "...", "teamName": "...", "locationName": "Remote (US/Canada)",
       "workplaceType": "Remote" | "OnSite" | "Hybrid",
       "isRemote": true|false, "isListed": true,
       "descriptionPlain": "...", "descriptionHtml": "<p>...</p>",
       "compensation": {"compensationTierSummary": "$150K – $200K", ...},
       "publishedAt": "2026-05-01T00:00:00Z", "updatedAt": "..."}
  ]}
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator

import structlog

from workflowai.discovery.base import JobSource, RawJob
from workflowai.utils.http import get_async_client, get_with_retry

log = structlog.get_logger(__name__)

# Match Ashby's compensationTierSummary like "$150K – $200K" or "AUD 120K - 160K"
_COMP_RE = re.compile(
    r"(?P<curr>[A-Z]{3}|\$|€|£|₹|AUD|USD|INR|GBP|EUR|CAD|AED)?\s*"
    r"(?P<min>[\d,]+)(?P<min_unit>[kKmM]?)\s*[–\-—]\s*"
    r"(?P<curr2>[A-Z]{3}|\$|€|£|₹)?\s*(?P<max>[\d,]+)(?P<max_unit>[kKmM]?)"
)

_CURRENCY_NORMALIZE = {
    "$": "USD", "€": "EUR", "£": "GBP", "₹": "INR",
}


class AshbySource(JobSource):
    PROVIDER = "ashby"

    def __init__(self, slug: str):
        self.slug = slug
        self.name = f"ashby:{slug}"
        self.url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true"

    async def fetch(self) -> AsyncIterator[RawJob]:
        async with get_async_client() as client:
            resp = await get_with_retry(client, self.url)
            resp.raise_for_status()
            payload = resp.json()

        jobs = payload.get("jobs", [])
        log.info("ashby.fetch", slug=self.slug, count=len(jobs))

        for j in jobs:
            if not j.get("isListed", True):
                continue
            try:
                yield self._to_raw(j)
            except Exception as e:                 # noqa: BLE001
                log.warning("ashby.parse_error", slug=self.slug, job_id=j.get("id"), error=str(e))

    def _to_raw(self, j: dict) -> RawJob:
        is_remote = j.get("isRemote")
        workplace = (j.get("workplaceType") or "").lower()
        remote = bool(is_remote) if is_remote is not None else (workplace == "remote")

        comp = j.get("compensation") or {}
        comp_summary = comp.get("compensationTierSummary") or ""
        salary_min, salary_max, currency = self._parse_comp(comp_summary)

        return RawJob(
            source=self.PROVIDER,
            source_job_id=str(j["id"]),
            company_name=self.slug.replace("-", " ").title(),
            title=(j.get("title") or "").strip(),
            apply_url=j.get("applyUrl") or j.get("jobUrl") or "",
            description=j.get("descriptionPlain") or "",
            description_html=j.get("descriptionHtml") or "",
            location_text=j.get("locationName") or "",
            remote=remote,
            salary_min=salary_min,
            salary_max=salary_max,
            salary_currency=currency,
            posted_at=j.get("publishedAt") or j.get("updatedAt"),
            raw={
                "id": j.get("id"),
                "departmentName": j.get("departmentName"),
                "workplaceType": j.get("workplaceType"),
                "compensationTierSummary": comp_summary,
            },
        )

    @staticmethod
    def _parse_comp(summary: str) -> tuple[int | None, int | None, str | None]:
        """Parse strings like '$150K – $200K' → (150000, 200000, 'USD')."""
        if not summary:
            return None, None, None
        m = _COMP_RE.search(summary)
        if not m:
            return None, None, None
        try:
            min_val = int(m.group("min").replace(",", ""))
            max_val = int(m.group("max").replace(",", ""))
            unit_min = (m.group("min_unit") or "").lower()
            unit_max = (m.group("max_unit") or "").lower()
            if unit_min == "k":
                min_val *= 1000
            if unit_max == "k":
                max_val *= 1000
            curr = m.group("curr") or m.group("curr2") or ""
            curr_normalized = _CURRENCY_NORMALIZE.get(curr.strip(), curr.strip().upper() or None)
            return min_val, max_val, curr_normalized
        except (ValueError, AttributeError):
            return None, None, None
