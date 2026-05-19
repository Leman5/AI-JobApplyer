"""Build LinkedIn job-search URLs from the user's profile targeting.

We don't fan out across every title separately — that'd burn search-query budget
fast. Instead we use LinkedIn's `keywords` field with an OR'd title list and one
search per country.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode


@dataclass
class LinkedInQuery:
    label: str                                      # human-readable, used in logs
    url: str
    country: str                                    # 'AU' / 'IN' (for downstream country tag)
    remote_only: bool


# LinkedIn 'geoId' is their internal location identifier. Hard-coding the
# country-level geoIds avoids a separate location-resolution API call.
GEO_IDS = {
    "AU": "101452733",      # Australia
    "IN": "102713980",      # India
}

# LinkedIn's `f_WT` (workType) param: 1=on-site, 2=remote, 3=hybrid.
WORK_TYPE_REMOTE = "2"


def build_queries(profile: dict[str, Any]) -> list[LinkedInQuery]:
    """One query per (country) — title OR-list goes in `keywords`.

    For AU: any work mode (user's target is broad — remote OR hybrid OR onsite).
    For IN: remote-only filter (user's main rule; FAANG/big-product onsite is
    covered separately via ATS adapters where we have working slugs).
    """
    titles = profile.get("target", {}).get("titles", []) or [
        "AI Engineer", "Machine Learning Engineer", "LLM Engineer"
    ]
    keywords = " OR ".join(f'"{t}"' for t in titles)

    queries: list[LinkedInQuery] = []

    locations = profile.get("target", {}).get("locations", [])
    for loc in locations:
        country = loc.get("country")
        if country not in GEO_IDS:
            continue
        remote_only = bool(loc.get("remote_only", False)) and not bool(loc.get("onsite_ok", False))

        params: dict[str, str] = {
            "keywords": keywords,
            "geoId": GEO_IDS[country],
            "f_TPR": "r604800",         # posted in the last 7 days
            "sortBy": "DD",              # date-descending
        }
        if remote_only or country == "IN":
            # IN: enforce remote-only per profile rule.
            # AU: user explicitly accepts any work mode, but ranking still prefers
            # remote — we don't filter here so AU pulls everything.
            if country == "IN":
                params["f_WT"] = WORK_TYPE_REMOTE

        url = "https://www.linkedin.com/jobs/search/?" + urlencode(params)
        queries.append(LinkedInQuery(
            label=f"{country}-{'remote' if country == 'IN' else 'any'}",
            url=url,
            country=country,
            remote_only=(country == "IN"),
        ))

    return queries
