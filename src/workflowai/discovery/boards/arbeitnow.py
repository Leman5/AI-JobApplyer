"""Arbeitnow public job-board API.

Endpoint: GET https://www.arbeitnow.com/api/job-board-api?page=N
Response:
  {"data": [{"slug": "...", "company_name": "...", "title": "...",
              "description": "<p>HTML</p>", "remote": true, "url": "...",
              "tags": [...], "job_types": ["full-time"], "location": "Berlin, Germany",
              "created_at": 1700000000}],
   "links": {"first": "...", "last": "...", "prev": null, "next": "..."},
   "meta": {"current_page": 1, "last_page": N, "per_page": 100, "total": NNN}}
"""

from __future__ import annotations

import html
import re
from collections.abc import AsyncIterator
from datetime import datetime, timezone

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


class ArbeitnowSource(JobSource):
    PROVIDER = "arbeitnow"
    name = "arbeitnow"

    def __init__(self, *, max_pages: int = 3):
        # Most AI-engineer-relevant jobs surface in the first few pages
        self.max_pages = max_pages
        self.base_url = "https://www.arbeitnow.com/api/job-board-api"

    async def fetch(self) -> AsyncIterator[RawJob]:
        async with get_async_client() as client:
            for page in range(1, self.max_pages + 1):
                url = f"{self.base_url}?page={page}"
                try:
                    resp = await get_with_retry(client, url)
                    resp.raise_for_status()
                    payload = resp.json()
                except Exception as e:             # noqa: BLE001
                    log.warning("arbeitnow.fetch_error", page=page, error=str(e))
                    break

                data = payload.get("data", [])
                if not data:
                    break

                log.info("arbeitnow.fetch_page", page=page, count=len(data))
                for j in data:
                    try:
                        yield self._to_raw(j)
                    except Exception as e:         # noqa: BLE001
                        log.warning("arbeitnow.parse_error", slug=j.get("slug"), error=str(e))

                meta = payload.get("meta") or {}
                if page >= meta.get("last_page", page):
                    break

    def _to_raw(self, j: dict) -> RawJob:
        description_html = j.get("description") or ""
        created = j.get("created_at")
        posted_at = (
            datetime.fromtimestamp(int(created), tz=timezone.utc).isoformat(timespec="seconds")
            if isinstance(created, (int, float)) else None
        )
        job_types = j.get("job_types") or []
        emp_type = None
        if job_types:
            first = job_types[0].lower().replace("-", "_")
            emp_type = "full_time" if "full" in first else first

        return RawJob(
            source=self.PROVIDER,
            source_job_id=j.get("slug") or "",
            company_name=(j.get("company_name") or "").strip(),
            title=(j.get("title") or "").strip(),
            apply_url=j.get("url") or "",
            description=_html_to_text(description_html),
            description_html=description_html,
            location_text=(j.get("location") or "").strip(),
            remote=bool(j.get("remote")) if j.get("remote") is not None else None,
            employment_type=emp_type,
            posted_at=posted_at,
            raw={"slug": j.get("slug"), "tags": j.get("tags")},
        )
