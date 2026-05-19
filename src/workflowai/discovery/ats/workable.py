"""Workable widget endpoint. Public.

Endpoint: GET https://apply.workable.com/api/v3/accounts/{slug}/jobs?details=true
(Older path /api/v1/widget/accounts/{slug} also works but the v3 path is more reliable
for getting full descriptions in one shot.)

Response: {"results": [...], "total": N, "limit": 10, "offset": 0}
Each job:
  {"id": "...", "title": "Senior AI Engineer",
   "url": "https://apply.workable.com/{slug}/j/ABC/",
   "shortlink": "...", "description": "<p>HTML</p>",
   "location": {"city": "Sydney", "country": "Australia", "countryCode": "AU", "region": "NSW"},
   "telecommuting": true, "workplace": "remote" | "on_site" | "hybrid",
   "function": "Engineering", "department": "...", "employment_type": "Full-time",
   "created_at": "2026-05-01T00:00:00Z"}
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


class WorkableSource(JobSource):
    PROVIDER = "workable"

    def __init__(self, slug: str):
        self.slug = slug
        self.name = f"workable:{slug}"
        self.url = f"https://apply.workable.com/api/v3/accounts/{slug}/jobs?details=true&limit=100"

    async def fetch(self) -> AsyncIterator[RawJob]:
        async with get_async_client() as client:
            offset = 0
            while True:
                resp = await get_with_retry(client, f"{self.url}&offset={offset}")
                resp.raise_for_status()
                payload = resp.json()
                results = payload.get("results", [])
                if not results:
                    break

                log.info("workable.fetch_page", slug=self.slug, offset=offset, count=len(results))
                for j in results:
                    try:
                        yield self._to_raw(j)
                    except Exception as e:         # noqa: BLE001
                        log.warning("workable.parse_error", slug=self.slug, job_id=j.get("id"), error=str(e))

                total = payload.get("total", offset + len(results))
                offset += len(results)
                if offset >= total or len(results) < 100:
                    break

    def _to_raw(self, j: dict) -> RawJob:
        loc = j.get("location") or {}
        country_code = loc.get("countryCode")
        loc_text_parts = [v for v in (loc.get("city"), loc.get("region"), loc.get("country")) if v]
        loc_text = ", ".join(loc_text_parts)

        workplace = (j.get("workplace") or "").lower()
        remote = workplace == "remote" or bool(j.get("telecommuting"))

        description_html = j.get("description") or ""
        emp_type = (j.get("employment_type") or "").lower().replace("-", "_").replace(" ", "_") or None

        return RawJob(
            source=self.PROVIDER,
            source_job_id=str(j.get("id") or j.get("shortlink")),
            company_name=self.slug.replace("-", " ").title(),
            title=(j.get("title") or "").strip(),
            apply_url=j.get("url") or j.get("shortlink") or "",
            description=_html_to_text(description_html),
            description_html=description_html,
            location_text=loc_text,
            country=country_code,
            remote=remote if workplace else None,
            employment_type=emp_type,
            posted_at=j.get("created_at") or j.get("published_on"),
            raw={"id": j.get("id"), "department": j.get("department")},
        )
