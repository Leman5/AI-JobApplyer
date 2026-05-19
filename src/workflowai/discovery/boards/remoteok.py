"""RemoteOK API. https://remoteok.com/api

Returns a JSON array where the FIRST element is a metadata/legal blob — must be skipped.
Each remaining element:
  {"id": "12345", "slug": "...", "epoch": 1700000000, "date": "2026-05-01T...",
   "company": "Acme", "company_logo": "...", "position": "Senior AI Engineer",
   "tags": ["python", "ml", "remote"], "logo": "...", "description": "<p>HTML</p>",
   "location": "Worldwide" | "USA Only" | "🌎 Worldwide" | "" ,
   "salary_min": 100000, "salary_max": 150000, "apply_url": "...",
   "url": "https://remoteok.com/remote-jobs/12345"}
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


class RemoteOKSource(JobSource):
    PROVIDER = "remoteok"
    name = "remoteok"

    def __init__(self, *, tag_filter: list[str] | None = None):
        """Optional `tag_filter` keeps only jobs whose tags intersect the list
        (case-insensitive). Useful: ['python', 'ml', 'ai']."""
        self.tag_filter = {t.lower() for t in (tag_filter or [])}
        self.url = "https://remoteok.com/api"

    async def fetch(self) -> AsyncIterator[RawJob]:
        async with get_async_client() as client:
            resp = await get_with_retry(client, self.url)
            resp.raise_for_status()
            payload = resp.json()

        if not isinstance(payload, list):
            log.warning("remoteok.unexpected_payload", type=type(payload).__name__)
            return

        # First element is legal/metadata
        if payload and payload[0].get("legal"):
            postings = payload[1:]
        else:
            postings = payload

        kept = 0
        for j in postings:
            tags_lower = {t.lower() for t in (j.get("tags") or [])}
            if self.tag_filter and not (self.tag_filter & tags_lower):
                continue
            try:
                yield self._to_raw(j)
                kept += 1
            except Exception as e:                 # noqa: BLE001
                log.warning("remoteok.parse_error", job_id=j.get("id"), error=str(e))

        log.info("remoteok.fetch", total=len(postings), kept=kept, tag_filter=sorted(self.tag_filter))

    def _to_raw(self, j: dict) -> RawJob:
        epoch = j.get("epoch")
        posted_at = datetime.fromtimestamp(int(epoch), tz=timezone.utc).isoformat(timespec="seconds") if epoch else j.get("date")
        description_html = j.get("description") or ""

        location_text = (j.get("location") or "").strip()
        # RemoteOK is remote-only by definition
        remote = True

        return RawJob(
            source=self.PROVIDER,
            source_job_id=str(j["id"]),
            company_name=(j.get("company") or "").strip(),
            title=(j.get("position") or "").strip(),
            apply_url=j.get("apply_url") or j.get("url") or "",
            description=_html_to_text(description_html),
            description_html=description_html,
            location_text=location_text or "Remote",
            remote=remote,
            salary_min=j.get("salary_min"),
            salary_max=j.get("salary_max"),
            salary_currency="USD" if j.get("salary_min") else None,
            posted_at=posted_at,
            raw={"id": j.get("id"), "tags": j.get("tags")},
        )
