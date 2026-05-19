"""SmartRecruiters Posting API. Public, no auth.

Endpoint:
  list:   GET https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=100&offset=N
  detail: GET https://api.smartrecruiters.com/v1/companies/{slug}/postings/{id}

The list endpoint returns minimal info per posting:
  {"offset": 0, "limit": 100, "totalFound": 234, "content": [
      {"id": "...", "name": "Software Engineer", "uuid": "...",
       "refNumber": "...", "company": {"identifier": "...", "name": "..."},
       "location": {"city": "Sydney", "region": "NSW", "country": "au", "remote": true,
                    "fullLocation": "Sydney, NSW, Australia"},
       "industry": {...}, "department": {...}, "function": {...},
       "typeOfEmployment": {"id": "permanent"},
       "experienceLevel": {...},
       "customField": [...],
       "ref": "..." (URL),
       "releasedDate": "2026-05-01T00:00:00Z"}]}

For full descriptions you'd hit `/postings/{id}` — but that's expensive in fan-out.
v1 of this adapter takes the list-only path: we get title/location/posted date/apply URL,
the LLM scorer can still decide based on those plus the company tier from companies.yaml.
The apply runner will fetch the full JD live anyway when it visits the page.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import structlog

from workflowai.discovery.base import JobSource, RawJob
from workflowai.utils.http import get_async_client, get_with_retry

log = structlog.get_logger(__name__)


class SmartRecruitersSource(JobSource):
    PROVIDER = "smartrecruiters"

    def __init__(self, slug: str):
        self.slug = slug
        self.name = f"smartrecruiters:{slug}"
        self.base_url = f"https://api.smartrecruiters.com/v1/companies/{slug}/postings"

    async def fetch(self) -> AsyncIterator[RawJob]:
        async with get_async_client() as client:
            offset = 0
            limit = 100
            while True:
                url = f"{self.base_url}?limit={limit}&offset={offset}"
                resp = await get_with_retry(client, url)
                resp.raise_for_status()
                payload = resp.json()
                postings = payload.get("content", [])
                if not postings:
                    break

                log.info("smartrecruiters.fetch_page", slug=self.slug, offset=offset, count=len(postings))
                for j in postings:
                    try:
                        yield self._to_raw(j)
                    except Exception as e:         # noqa: BLE001
                        log.warning("smartrecruiters.parse_error", slug=self.slug, posting_id=j.get("id"), error=str(e))

                total = payload.get("totalFound", offset + len(postings))
                offset += len(postings)
                if offset >= total or len(postings) < limit:
                    break

    def _to_raw(self, j: dict) -> RawJob:
        loc = j.get("location") or {}
        country_code = (loc.get("country") or "").upper() or None
        loc_text = loc.get("fullLocation") or ", ".join(
            v for v in (loc.get("city"), loc.get("region"), loc.get("country")) if v
        )
        emp_type_raw = ((j.get("typeOfEmployment") or {}).get("id") or "").lower()
        emp_type = "full_time" if emp_type_raw == "permanent" else (emp_type_raw or None)
        remote = bool(loc.get("remote")) if loc.get("remote") is not None else None

        company_name = (j.get("company") or {}).get("name") or self.slug

        return RawJob(
            source=self.PROVIDER,
            source_job_id=str(j["id"]),
            company_name=company_name,
            title=(j.get("name") or "").strip(),
            apply_url=j.get("ref") or "",
            location_text=loc_text,
            country=country_code,
            remote=remote,
            employment_type=emp_type,
            posted_at=j.get("releasedDate"),
            raw={"id": j.get("id"), "department": (j.get("department") or {}).get("label")},
        )
