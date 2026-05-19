"""Orchestrator unit test — fully offline. Uses a synthetic source that yields
3 RawJobs (2 unique, 1 duplicate of the first). Verifies dedup behavior and
that the company_id_lookup tagging works."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from workflowai.db.dao import CompanyDAO, JobDAO, connect
from workflowai.discovery.base import JobSource, RawJob
from workflowai.discovery.normalizer import normalize_to_canonical
from workflowai.discovery.orchestrator import _run_source


class _StubSource(JobSource):
    name = "greenhouse:stubco"

    async def fetch(self) -> AsyncIterator[RawJob]:
        # 3 entries: #1 unique, #2 unique, #3 same canonical_hash as #1
        yield RawJob(source="greenhouse", source_job_id="1", company_name="StubCo",
                     title="AI Engineer", apply_url="https://x.com/1",
                     location_text="Sydney, AU")
        yield RawJob(source="greenhouse", source_job_id="2", company_name="StubCo",
                     title="ML Platform Engineer", apply_url="https://x.com/2",
                     location_text="Remote")
        yield RawJob(source="greenhouse", source_job_id="3", company_name="StubCo",
                     title="AI Engineer", apply_url="https://x.com/1",       # dup hash
                     location_text="Sydney, AU")


@pytest.mark.asyncio
async def test_orchestrator_dedup_and_count(tmp_path):
    db_path = tmp_path / "orch.db"
    from workflowai.db.migrations import apply_migrations
    apply_migrations(db_path)

    conn = connect(db_path)
    try:
        CompanyDAO.upsert(conn, name="StubCo", ats_provider="greenhouse",
                          ats_slug="stubco", tier="ai_native")
        lookup = {("greenhouse", "stubco"): 1}

        result = await _run_source(_StubSource(), conn, lookup)

        assert result.fetched == 3
        assert result.inserted == 2                # job#1 and #2 unique
        assert result.duplicates == 1              # job#3 is dup of #1
        assert result.error is None

        # Confirm in DB
        rows = list(conn.execute("SELECT title, country FROM jobs ORDER BY id"))
        assert len(rows) == 2
        titles = {r["title"] for r in rows}
        assert titles == {"AI Engineer", "ML Platform Engineer"}
        # Country inference: "Sydney, AU" → AU; "Remote" → None
        countries = {r["country"] for r in rows}
        assert "AU" in countries
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_orchestrator_propagates_company_id(tmp_path):
    db_path = tmp_path / "orch2.db"
    from workflowai.db.migrations import apply_migrations
    apply_migrations(db_path)

    conn = connect(db_path)
    try:
        cid = CompanyDAO.upsert(conn, name="StubCo", ats_provider="greenhouse",
                                ats_slug="stubco", tier="ai_native")
        lookup = {("greenhouse", "stubco"): cid}

        await _run_source(_StubSource(), conn, lookup)

        rows = list(conn.execute("SELECT company_id FROM jobs"))
        assert all(r["company_id"] == cid for r in rows)
    finally:
        conn.close()
