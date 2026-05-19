"""Board adapter unit tests — exercise the parsers against fixed payloads."""

from __future__ import annotations

from workflowai.discovery.boards.arbeitnow import ArbeitnowSource
from workflowai.discovery.boards.remoteok import RemoteOKSource
from workflowai.discovery.boards.remotive import RemotiveSource


def test_remoteok_parser():
    src = RemoteOKSource()
    raw = src._to_raw({
        "id": 999,
        "epoch": 1715000000,
        "company": "Acme Remote",
        "position": "Senior Python Engineer",
        "url": "https://remoteok.com/remote-jobs/999",
        "apply_url": "https://acme.com/jobs/999/apply",
        "description": "<p>Build cool stuff.</p>",
        "location": "🌎 Worldwide",
        "salary_min": 100000,
        "salary_max": 150000,
        "tags": ["python", "ai"],
    })
    assert raw.source == "remoteok"
    assert raw.title == "Senior Python Engineer"
    assert raw.company_name == "Acme Remote"
    assert raw.remote is True
    assert raw.salary_min == 100000
    assert raw.salary_currency == "USD"


def test_remotive_parser():
    src = RemotiveSource()
    raw = src._to_raw({
        "id": 12345,
        "title": "ML Engineer (Remote)",
        "company_name": "Remoticorp",
        "category": "Software Development",
        "tags": ["python", "ml"],
        "job_type": "full_time",
        "publication_date": "2026-05-01T00:00:00",
        "candidate_required_location": "Worldwide",
        "salary": "$120K - $160K",
        "description": "<p>Remote ML role.</p>",
        "url": "https://remotive.com/remote-jobs/12345",
    })
    assert raw.title == "ML Engineer (Remote)"
    assert raw.remote is True
    assert raw.employment_type == "full_time"
    assert "Remote ML role" in raw.description


def test_arbeitnow_parser():
    src = ArbeitnowSource()
    raw = src._to_raw({
        "slug": "ai-engineer-acme",
        "title": "AI Engineer",
        "company_name": "Acme GmbH",
        "url": "https://www.arbeitnow.com/jobs/ai-engineer-acme",
        "description": "<p>Berlin office.</p>",
        "location": "Berlin, Germany",
        "remote": False,
        "job_types": ["full-time"],
        "tags": ["python", "ai"],
        "created_at": 1715000000,
    })
    assert raw.title == "AI Engineer"
    assert raw.company_name == "Acme GmbH"
    assert raw.location_text == "Berlin, Germany"
    assert raw.remote is False
    assert raw.employment_type == "full_time"
