"""Remotive API. https://remotive.com/api/remote-jobs

Their docs ask 'max 4 calls/day' so we cache in DB (the orchestrator handles that
via canonical_hash dedup; same job posting won't reinsert).

Query: ?category=software-dev|data&limit=50
Response:
  {"0-legal-notice": "...", "job-count": 100, "jobs": [
      {"id": 12345, "url": "https://remotive.com/remote-jobs/...", "title": "...",
       "company_name": "...", "category": "Software Development",
       "tags": ["python", "ml"], "job_type": "full_time",
       "publication_date": "2026-05-01T00:00:00", "candidate_required_location": "Worldwide",
       "salary": "$100K - $150K", "description": "<p>HTML</p>", "company_logo": "..."}]}
"""

from __future__ import annotations

import html
import re
from collections.abc import AsyncIterator

import structlog

from workflowai.discovery.base import JobSource, RawJob
from workflowai.utils.http import get_async_client, get_with_retry

log = structlog.get_logger(__name__)

_HTML_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")


def _html_to_text(s: str) -> str:
    if not s:
        return ""
    return _WS.sub(" ", _HTML_TAG.sub(" ", html.unescape(s))).strip()


class RemotiveSource(JobSource):
    PROVIDER = "remotive"
    name = "remotive"

    def __init__(self, *, categories: list[str] | None = None, limit: int = 50):
        # Remotive categories that match AI engineer roles
        self.categories = categories or ["software-dev", "data"]
        self.limit = limit

    async def fetch(self) -> AsyncIterator[RawJob]:
        async with get_async_client() as client:
            for cat in self.categories:
                url = f"https://remotive.com/api/remote-jobs?category={cat}&limit={self.limit}"
                try:
                    resp = await get_with_retry(client, url)
                    resp.raise_for_status()
                    payload = resp.json()
                except Exception as e:             # noqa: BLE001
                    log.warning("remotive.fetch_error", category=cat, error=str(e))
                    continue

                jobs = payload.get("jobs", [])
                log.info("remotive.fetch", category=cat, count=len(jobs))

                for j in jobs:
                    try:
                        yield self._to_raw(j)
                    except Exception as e:         # noqa: BLE001
                        log.warning("remotive.parse_error", job_id=j.get("id"), error=str(e))

    def _to_raw(self, j: dict) -> RawJob:
        description_html = j.get("description") or ""
        location_text = (j.get("candidate_required_location") or "Worldwide").strip()
        emp_type_raw = (j.get("job_type") or "").lower().replace("-", "_")

        return RawJob(
            source=self.PROVIDER,
            source_job_id=str(j["id"]),
            company_name=(j.get("company_name") or "").strip(),
            title=(j.get("title") or "").strip(),
            apply_url=j.get("url") or "",
            description=_html_to_text(description_html),
            description_html=description_html,
            location_text=location_text,
            remote=True,
            employment_type=emp_type_raw or None,
            posted_at=j.get("publication_date"),
            raw={"id": j.get("id"), "tags": j.get("tags"), "salary_text": j.get("salary")},
        )
