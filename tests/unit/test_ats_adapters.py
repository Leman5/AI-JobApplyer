"""ATS adapter unit tests — exercise the _to_raw parsers against fixed payloads.
Avoids any network calls; live integration test lives in tests/integration."""

from __future__ import annotations

from workflowai.discovery.ats.ashby import AshbySource
from workflowai.discovery.ats.greenhouse import GreenhouseSource
from workflowai.discovery.ats.lever import LeverSource
from workflowai.discovery.ats.recruitee import RecruiteeSource
from workflowai.discovery.ats.smartrecruiters import SmartRecruitersSource
from workflowai.discovery.ats.workable import WorkableSource


# ───────────── greenhouse ─────────────
def test_greenhouse_parser():
    src = GreenhouseSource("anthropic")
    raw = src._to_raw({
        "id": 4567,
        "title": "Senior AI Engineer",
        "absolute_url": "https://boards.greenhouse.io/anthropic/jobs/4567",
        "content": "<p>Build the next generation of <strong>safe</strong> AI.</p>",
        "location": {"name": "Remote, US"},
        "updated_at": "2026-05-01T10:00:00Z",
    })
    assert raw.source == "greenhouse"
    assert raw.source_job_id == "4567"
    assert raw.title == "Senior AI Engineer"
    assert "Build the next generation" in raw.description
    assert "<p>" not in raw.description                # html stripped
    assert raw.apply_url.endswith("/4567")
    assert raw.location_text == "Remote, US"
    assert raw.posted_at == "2026-05-01T10:00:00Z"


# ───────────── lever ─────────────
def test_lever_parser():
    src = LeverSource("netflix")
    raw = src._to_raw({
        "id": "abc-123",
        "text": "ML Platform Engineer",
        "applyUrl": "https://jobs.lever.co/netflix/abc-123/apply",
        "hostedUrl": "https://jobs.lever.co/netflix/abc-123",
        "descriptionPlain": "Build retrieval infra at scale.",
        "description": "<p>Build retrieval infra at scale.</p>",
        "categories": {"location": "Los Gatos, CA", "team": "ML Infra", "commitment": "Full-time"},
        "createdAt": 1700000000000,
    })
    assert raw.source == "lever"
    assert raw.title == "ML Platform Engineer"
    assert raw.apply_url == "https://jobs.lever.co/netflix/abc-123/apply"
    assert raw.location_text == "Los Gatos, CA"
    assert raw.employment_type == "full_time"
    assert raw.posted_at is not None and "2023" in raw.posted_at


def test_lever_commitment_variants():
    src = LeverSource("x")
    assert src._normalize_commitment("Full-Time") == "full_time"
    assert src._normalize_commitment("Part Time") == "part_time"
    assert src._normalize_commitment("Contract") == "contract"
    assert src._normalize_commitment(None) is None


# ───────────── ashby ─────────────
def test_ashby_parser_with_comp():
    src = AshbySource("openai")
    raw = src._to_raw({
        "id": "xyz",
        "title": "Applied AI Engineer",
        "applyUrl": "https://jobs.ashbyhq.com/openai/xyz/apply",
        "jobUrl": "https://jobs.ashbyhq.com/openai/xyz",
        "descriptionPlain": "Work on agents.",
        "descriptionHtml": "<p>Work on agents.</p>",
        "locationName": "Remote — Worldwide",
        "isRemote": True,
        "isListed": True,
        "workplaceType": "Remote",
        "compensation": {"compensationTierSummary": "$200K – $280K"},
        "publishedAt": "2026-05-01T00:00:00Z",
    })
    assert raw.title == "Applied AI Engineer"
    assert raw.remote is True
    assert raw.salary_min == 200000
    assert raw.salary_max == 280000
    assert raw.salary_currency == "USD"


def test_ashby_comp_parser_kk_suffix():
    """Test the salary parser directly with various formats."""
    parse = AshbySource._parse_comp
    assert parse("$150K – $200K") == (150000, 200000, "USD")
    assert parse("AUD 120K - 160K") == (120000, 160000, "AUD")
    assert parse("£90K — £120K") == (90000, 120000, "GBP")
    assert parse("") == (None, None, None)
    assert parse("Competitive") == (None, None, None)


# ───────────── workable ─────────────
def test_workable_parser():
    src = WorkableSource("canva")
    raw = src._to_raw({
        "id": "wkb-12",
        "shortlink": "https://apply.workable.com/canva/j/ABC/",
        "title": "AI Engineer",
        "url": "https://apply.workable.com/canva/j/ABC/",
        "description": "<p>Join us.</p>",
        "location": {"city": "Sydney", "region": "NSW", "country": "Australia", "countryCode": "AU"},
        "telecommuting": False,
        "workplace": "hybrid",
        "employment_type": "Full-time",
        "created_at": "2026-05-01T00:00:00Z",
    })
    assert raw.title == "AI Engineer"
    assert raw.country == "AU"
    assert raw.remote is False
    assert raw.employment_type == "full_time"
    assert "Join us" in raw.description


# ───────────── recruitee ─────────────
def test_recruitee_parser():
    src = RecruiteeSource("acme")
    raw = src._to_raw({
        "id": 555,
        "title": "Senior ML Engineer",
        "careers_apply_url": "https://acme.recruitee.com/o/senior-ml-engineer/apply",
        "careers_url": "https://acme.recruitee.com/o/senior-ml-engineer",
        "description": "<p>ML for industrial robots.</p>",
        "city": "Amsterdam",
        "country": "Netherlands",
        "country_code": "NL",
        "remote": False,
        "employment_type_code": "permanent",
        "salary": {"min": 80000, "max": 110000, "currency": "EUR"},
        "published_at": "2026-04-15T00:00:00Z",
    })
    assert raw.country == "NL"
    assert raw.remote is False
    assert raw.employment_type == "full_time"
    assert raw.salary_min == 80000
    assert raw.salary_currency == "EUR"


# ───────────── smartrecruiters ─────────────
def test_smartrecruiters_parser():
    src = SmartRecruitersSource("Atlassian")
    raw = src._to_raw({
        "id": "sr-789",
        "name": "Staff AI Engineer",
        "company": {"name": "Atlassian", "identifier": "Atlassian"},
        "location": {
            "city": "Sydney", "region": "NSW", "country": "au",
            "fullLocation": "Sydney, NSW, Australia",
            "remote": False,
        },
        "typeOfEmployment": {"id": "permanent"},
        "releasedDate": "2026-05-01T00:00:00Z",
        "ref": "https://jobs.smartrecruiters.com/Atlassian/sr-789",
    })
    assert raw.country == "AU"
    assert raw.location_text == "Sydney, NSW, Australia"
    assert raw.remote is False
    assert raw.employment_type == "full_time"
    assert raw.apply_url.endswith("/sr-789")
    assert raw.company_name == "Atlassian"
