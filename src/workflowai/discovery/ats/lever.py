"""Lever Postings API. Public, no auth.

Endpoint: GET https://api.lever.co/v0/postings/{slug}?mode=json
(EU-hosted boards: https://api.eu.lever.co/...)

Response: a list of postings (NOT wrapped in an object), each like
  {"id": "...", "text": "Senior Engineer", "hostedUrl": "https://jobs.lever.co/.../",
   "applyUrl": "...", "categories": {"location": "Remote - US", "team": "...", "commitment": "Full-Time"},
   "descriptionPlain": "...", "description": "<p>HTML</p>",
   "createdAt": 1700000000000  // milliseconds since epoch
  }
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime, timezone

import structlog

from workflowai.discovery.base import JobSource, RawJob
from workflowai.utils.http import get_async_client, get_with_retry

log = structlog.get_logger(__name__)


class LeverSource(JobSource):
    PROVIDER = "lever"

    def __init__(self, slug: str, *, eu: bool = False):
        self.slug = slug
        self.name = f"lever:{slug}"
        host = "api.eu.lever.co" if eu else "api.lever.co"
        self.url = f"https://{host}/v0/postings/{slug}?mode=json"

    async def fetch(self) -> AsyncIterator[RawJob]:
        async with get_async_client() as client:
            resp = await get_with_retry(client, self.url)
            resp.raise_for_status()
            payload = resp.json()

        # Lever returns a bare array
        if isinstance(payload, dict) and "data" in payload:
            postings = payload["data"]
        else:
            postings = payload

        log.info("lever.fetch", slug=self.slug, count=len(postings))

        for j in postings:
            try:
                yield self._to_raw(j)
            except Exception as e:                 # noqa: BLE001
                log.warning("lever.parse_error", slug=self.slug, posting_id=j.get("id"), error=str(e))

    def _to_raw(self, j: dict) -> RawJob:
        cats = j.get("categories") or {}
        location = cats.get("location", "")
        commitment = cats.get("commitment")        # "Full-Time" | "Part-Time" | ...
        created_ms = j.get("createdAt")
        posted_at = (
            datetime.fromtimestamp(int(created_ms) / 1000, tz=timezone.utc).isoformat(timespec="seconds")
            if created_ms else None
        )

        return RawJob(
            source=self.PROVIDER,
            source_job_id=str(j["id"]),
            company_name=self.slug.replace("-", " ").title(),
            title=(j.get("text") or "").strip(),
            apply_url=j.get("applyUrl") or j.get("hostedUrl") or "",
            description=j.get("descriptionPlain") or "",
            description_html=j.get("description") or "",
            location_text=location,
            employment_type=self._normalize_commitment(commitment),
            posted_at=posted_at,
            raw={"id": j.get("id"), "lever_team": cats.get("team")},
        )

    @staticmethod
    def _normalize_commitment(c: str | None) -> str | None:
        if not c:
            return None
        m = c.lower().replace("-", "_").replace(" ", "_")
        if "full" in m:
            return "full_time"
        if "part" in m:
            return "part_time"
        if "contract" in m or "freelance" in m:
            return "contract"
        if "intern" in m:
            return "internship"
        return m
