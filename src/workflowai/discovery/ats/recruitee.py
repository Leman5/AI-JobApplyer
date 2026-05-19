"""Recruitee public offers API. No auth.

Endpoint: GET https://{slug}.recruitee.com/api/offers/   (tenant subdomain, NOT a central host)

Response: {"offers": [
    {"id": 12345, "title": "...", "slug": "...", "careers_url": "https://{slug}.recruitee.com/o/...",
     "careers_apply_url": "...", "description": "<p>HTML</p>",
     "city": "Sydney", "country": "Australia", "country_code": "AU",
     "remote": true, "employment_type_code": "permanent",
     "salary": {"min": 100000, "max": 150000, "currency": "USD"},
     "published_at": "..."}]}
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


class RecruiteeSource(JobSource):
    PROVIDER = "recruitee"

    def __init__(self, slug: str):
        self.slug = slug
        self.name = f"recruitee:{slug}"
        self.url = f"https://{slug}.recruitee.com/api/offers/"

    async def fetch(self) -> AsyncIterator[RawJob]:
        async with get_async_client() as client:
            resp = await get_with_retry(client, self.url)
            resp.raise_for_status()
            payload = resp.json()

        offers = payload.get("offers", [])
        log.info("recruitee.fetch", slug=self.slug, count=len(offers))

        for j in offers:
            try:
                yield self._to_raw(j)
            except Exception as e:                 # noqa: BLE001
                log.warning("recruitee.parse_error", slug=self.slug, offer_id=j.get("id"), error=str(e))

    def _to_raw(self, j: dict) -> RawJob:
        loc_text = ", ".join(v for v in (j.get("city"), j.get("country")) if v)
        salary = j.get("salary") or {}
        description_html = j.get("description") or ""
        emp_type_raw = (j.get("employment_type_code") or "").lower()
        emp_type = "full_time" if "permanent" in emp_type_raw else emp_type_raw.replace("-", "_") or None

        return RawJob(
            source=self.PROVIDER,
            source_job_id=str(j["id"]),
            company_name=self.slug.replace("-", " ").title(),
            title=(j.get("title") or "").strip(),
            apply_url=j.get("careers_apply_url") or j.get("careers_url") or "",
            description=_html_to_text(description_html),
            description_html=description_html,
            location_text=loc_text,
            country=j.get("country_code"),
            remote=bool(j.get("remote")) if j.get("remote") is not None else None,
            employment_type=emp_type,
            salary_min=salary.get("min"),
            salary_max=salary.get("max"),
            salary_currency=salary.get("currency"),
            posted_at=j.get("published_at"),
            raw={"id": j.get("id"), "department": j.get("department")},
        )
