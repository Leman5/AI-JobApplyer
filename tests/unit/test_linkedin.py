"""Tests for LinkedIn discovery: rate limit gating, query builder, helpers.
Does NOT launch a browser — that's left to manual integration testing on a real
LinkedIn session."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from workflowai.discovery.linkedin.queries import GEO_IDS, build_queries
from workflowai.discovery.linkedin.rate_limits import (
    DAILY_JOBS_CAP,
    DAILY_SEARCHES_CAP,
    can_run_linkedin_today,
    record_jobs_scraped,
    record_search,
    trigger_checkpoint_pause,
)
from workflowai.discovery.linkedin.tools import _extract_linkedin_job_id, _parse_posted_age_to_iso


PROFILE = {
    "target": {
        "titles": ["AI Engineer", "ML Engineer"],
        "locations": [
            {"country": "AU", "remote_only": True, "onsite_ok": True},
            {"country": "IN", "remote_only": True, "onsite_ok": False},
        ],
    },
}


# ─── queries ─────────────────────────────────────────────────────────────
def test_build_queries_returns_one_per_country():
    qs = build_queries(PROFILE)
    countries = {q.country for q in qs}
    assert countries == {"AU", "IN"}


def test_build_queries_uses_correct_geo_ids():
    qs = build_queries(PROFILE)
    au = next(q for q in qs if q.country == "AU")
    in_ = next(q for q in qs if q.country == "IN")
    assert GEO_IDS["AU"] in au.url
    assert GEO_IDS["IN"] in in_.url


def test_in_query_enforces_remote_filter():
    """IN query MUST have f_WT=2 (remote) per profile.target.locations rule."""
    qs = build_queries(PROFILE)
    in_q = next(q for q in qs if q.country == "IN")
    assert "f_WT=2" in in_q.url
    assert in_q.remote_only is True


def test_au_query_does_not_filter_work_type():
    """AU accepts any work mode per user setup."""
    qs = build_queries(PROFILE)
    au_q = next(q for q in qs if q.country == "AU")
    assert "f_WT" not in au_q.url


def test_build_queries_keywords_or_titles():
    qs = build_queries(PROFILE)
    for q in qs:
        # URL-encoded OR of titles
        assert "AI+Engineer" in q.url or "AI%20Engineer" in q.url
        assert "OR" in q.url


def test_build_queries_skips_unknown_country():
    profile = {"target": {"titles": ["X"], "locations": [{"country": "ZZ"}]}}
    qs = build_queries(profile)
    assert qs == []


# ─── rate limits ─────────────────────────────────────────────────────────
def test_can_run_fresh_day(db):
    v = can_run_linkedin_today(db)
    assert v.can_run is True
    assert v.searches_used == 0
    assert v.jobs_used == 0
    assert v.searches_remaining == DAILY_SEARCHES_CAP
    assert v.jobs_remaining == DAILY_JOBS_CAP


def test_record_search_increments(db):
    record_search(db)
    v = can_run_linkedin_today(db)
    assert v.searches_used == 1
    assert v.searches_remaining == DAILY_SEARCHES_CAP - 1


def test_search_cap_blocks_run(db):
    for _ in range(DAILY_SEARCHES_CAP):
        record_search(db)
    v = can_run_linkedin_today(db)
    assert v.can_run is False
    assert "daily_search_cap_reached" in v.reason


def test_job_cap_blocks_run(db):
    record_jobs_scraped(db, DAILY_JOBS_CAP)
    v = can_run_linkedin_today(db)
    assert v.can_run is False
    assert "daily_job_cap_reached" in v.reason


def test_checkpoint_pause_blocks_run(db):
    trigger_checkpoint_pause(db, days=7)
    v = can_run_linkedin_today(db)
    assert v.can_run is False
    assert "paused_until" in v.reason
    assert v.paused_until is not None


def test_record_jobs_zero_is_noop(db):
    record_jobs_scraped(db, 0)
    v = can_run_linkedin_today(db)
    assert v.jobs_used == 0


# ─── helpers ─────────────────────────────────────────────────────────────
def test_extract_linkedin_job_id_canonical():
    assert _extract_linkedin_job_id("https://www.linkedin.com/jobs/view/3654321/") == "3654321"
    assert _extract_linkedin_job_id("linkedin.com/jobs/view/123") == "123"


def test_extract_linkedin_job_id_comm_url():
    # Email-alert URLs use the /comm/jobs/view/ pattern — should also match
    assert _extract_linkedin_job_id(
        "https://www.linkedin.com/comm/jobs/view/987654321?trackingId=..."
    ) == "987654321"


def test_extract_linkedin_job_id_none_for_bad_url():
    assert _extract_linkedin_job_id("") is None
    assert _extract_linkedin_job_id("https://example.com/jobs") is None


def test_parse_posted_age_days_ago():
    iso = _parse_posted_age_to_iso("2 days ago")
    assert iso is not None
    parsed = datetime.fromisoformat(iso)
    delta = datetime.now(timezone.utc) - parsed
    assert 1.5 * 86400 < delta.total_seconds() < 2.5 * 86400


def test_parse_posted_age_hours_ago():
    iso = _parse_posted_age_to_iso("3 hours ago")
    parsed = datetime.fromisoformat(iso)
    delta = datetime.now(timezone.utc) - parsed
    assert 2.5 * 3600 < delta.total_seconds() < 3.5 * 3600


def test_parse_posted_age_yesterday():
    iso = _parse_posted_age_to_iso("Yesterday")
    parsed = datetime.fromisoformat(iso)
    delta = datetime.now(timezone.utc) - parsed
    assert 0.9 * 86400 < delta.total_seconds() < 1.1 * 86400


def test_parse_posted_age_unparseable():
    assert _parse_posted_age_to_iso("") is None
    assert _parse_posted_age_to_iso("blah") is None
