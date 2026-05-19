"""Greenhouse Job Board API. Public, no auth.

Endpoint: GET https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true
Response shape:
  {"jobs": [{"id": 4567, "title": "...", "absolute_url": "https://boards.greenhouse.io/...",
             "content": "<p>HTML…</p>", "location": {"name": "Remote, US"},
             "updated_at": "2026-05-01T00:00:00Z", "departments": [...], "offices": [...]}],
   "meta": {...}}

`content=true` is mandatory or `content` is null. Description is HTML — we strip to plain.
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


class GreenhouseSource(JobSource):
    """One instance per company slug."""

    PROVIDER = "greenhouse"

    def __init__(self, slug: str):
        self.slug = slug
        self.name = f"greenhouse:{slug}"
        self.url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"

    async def fetch(self) -> AsyncIterator[RawJob]:
        async with get_async_client() as client:
            resp = await get_with_retry(client, self.url)
            resp.raise_for_status()
            payload = resp.json()

        jobs = payload.get("jobs", [])
        log.info("greenhouse.fetch", slug=self.slug, count=len(jobs))

        for j in jobs:
            try:
                yield self._to_raw(j)
            except Exception as e:                 # noqa: BLE001
                log.warning("greenhouse.parse_error", slug=self.slug, job_id=j.get("id"), error=str(e))

    def _to_raw(self, j: dict) -> RawJob:
        loc_name = (j.get("location") or {}).get("name", "")
        content_html = j.get("content") or ""

        return RawJob(
            source=self.PROVIDER,
            source_job_id=str(j["id"]),
            company_name=self._company_from_url(j.get("absolute_url", "")),
            title=j.get("title", "").strip(),
            apply_url=j.get("absolute_url", ""),
            description=_html_to_text(content_html),
            description_html=content_html,
            location_text=loc_name,
            posted_at=j.get("updated_at"),
            raw={"id": j.get("id"), "updated_at": j.get("updated_at")},
        )

    def _company_from_url(self, url: str) -> str:
        """Fallback when the API response doesn't include the company name explicitly.
        Greenhouse URLs look like https://boards.greenhouse.io/{slug}/jobs/{id} — slug is
        usually a normalized form of the company name."""
        return self.slug.replace("-", " ").title()
