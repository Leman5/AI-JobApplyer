"""WeWorkRemotely RSS feeds. No JSON API.

Feed URLs (one per category):
  https://weworkremotely.com/categories/remote-programming-jobs.rss
  https://weworkremotely.com/categories/remote-full-stack-programming-jobs.rss
  https://weworkremotely.com/categories/remote-back-end-programming-jobs.rss
  https://weworkremotely.com/categories/remote-data-science-jobs.rss
  https://weworkremotely.com/categories/remote-devops-sysadmin-jobs.rss

Each <item>:
  <title>Company: Role</title>
  <link>https://weworkremotely.com/remote-jobs/{slug}</link>
  <description>Plain-ish text — sometimes HTML</description>
  <pubDate>RFC822</pubDate>
  <region>USA Only | Worldwide | Anywhere | ...</region> (sometimes)
  <guid>...</guid>
"""

from __future__ import annotations

import html
import re
from collections.abc import AsyncIterator

import feedparser
import structlog

from workflowai.discovery.base import JobSource, RawJob
from workflowai.utils.http import get_async_client, get_with_retry

log = structlog.get_logger(__name__)

DEFAULT_FEEDS = [
    "https://weworkremotely.com/categories/remote-programming-jobs.rss",
    "https://weworkremotely.com/categories/remote-full-stack-programming-jobs.rss",
    "https://weworkremotely.com/categories/remote-back-end-programming-jobs.rss",
]

_HTML_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")
# Titles look like "Company Name: Senior AI Engineer" - sometimes the colon is en-dash
# (U+2013) or em-dash (U+2014). Using unicode escapes keeps the source file ASCII-only.
_TITLE_SPLIT = re.compile("\\s*[:–—]\\s*")


def _html_to_text(s: str) -> str:
    if not s:
        return ""
    return _WS.sub(" ", _HTML_TAG.sub(" ", html.unescape(s))).strip()


class WeWorkRemotelySource(JobSource):
    PROVIDER = "wwr"
    name = "wwr"

    def __init__(self, feeds: list[str] | None = None):
        self.feeds = feeds or DEFAULT_FEEDS

    async def fetch(self) -> AsyncIterator[RawJob]:
        async with get_async_client() as client:
            for feed_url in self.feeds:
                try:
                    resp = await get_with_retry(client, feed_url)
                    resp.raise_for_status()
                except Exception as e:             # noqa: BLE001
                    log.warning("wwr.feed_error", url=feed_url, error=str(e))
                    continue

                parsed = feedparser.parse(resp.text)
                entries = parsed.get("entries", [])
                log.info("wwr.fetch_feed", url=feed_url, count=len(entries))

                for entry in entries:
                    try:
                        raw = self._to_raw(entry)
                        if raw:
                            yield raw
                    except Exception as e:         # noqa: BLE001
                        log.warning("wwr.parse_error", error=str(e), entry_id=entry.get("id"))

    def _to_raw(self, entry) -> RawJob | None:
        title_raw = (entry.get("title") or "").strip()
        if not title_raw:
            return None

        # Try to split "Company: Title"
        parts = _TITLE_SPLIT.split(title_raw, maxsplit=1)
        if len(parts) == 2:
            company, title = parts[0].strip(), parts[1].strip()
        else:
            company, title = "Unknown", title_raw

        link = (entry.get("link") or "").strip()
        guid = (entry.get("id") or link).strip()
        description_html = entry.get("summary") or entry.get("description") or ""
        region = entry.get("region") or ""        # WWR puts location hints in custom field; may be missing

        return RawJob(
            source=self.PROVIDER,
            source_job_id=guid,
            company_name=company,
            title=title,
            apply_url=link,
            description=_html_to_text(description_html),
            description_html=description_html,
            location_text=region or "Remote",
            remote=True,
            posted_at=entry.get("published") or entry.get("updated"),
            raw={"guid": guid},
        )
