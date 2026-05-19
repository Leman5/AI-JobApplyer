"""Fan out across sources, dedupe via canonical_hash, persist to SQLite.

Concurrency: each source is its own task, but inside each source the http util's
global semaphore caps simultaneous HTTP requests across the whole process.

Errors per-source are isolated: a failing Greenhouse board doesn't stop a Lever fetch.
"""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass

import structlog

from workflowai.config import get_settings, load_companies
from workflowai.db.dao import CompanyDAO, JobDAO, bulk_seed_companies, connect
from workflowai.db.migrations import apply_migrations
from workflowai.discovery.ats import ATS_REGISTRY
from workflowai.discovery.base import JobSource
from workflowai.discovery.boards import BOARD_REGISTRY
from workflowai.discovery.normalizer import normalize_to_canonical

log = structlog.get_logger(__name__)


@dataclass
class SourceResult:
    name: str
    fetched: int = 0
    inserted: int = 0
    duplicates: int = 0
    error: str | None = None

    def __str__(self) -> str:
        status = f"error={self.error}" if self.error else f"fetched={self.fetched} new={self.inserted} dup={self.duplicates}"
        return f"  {self.name:35s}  {status}"


async def _run_source(source: JobSource, conn: sqlite3.Connection,
                       company_id_lookup: dict[tuple[str, str], int]) -> SourceResult:
    result = SourceResult(name=source.name)
    try:
        async for raw in source.fetch():
            result.fetched += 1
            canonical = normalize_to_canonical(raw)

            # Tag with company_id if we have one mapped
            key = (raw.source, _slug_from_source_name(source.name))
            if key in company_id_lookup:
                canonical["company_id"] = company_id_lookup[key]

            inserted_id = JobDAO.insert(conn, **canonical)
            if inserted_id is None:
                result.duplicates += 1
            else:
                result.inserted += 1
    except Exception as e:                         # noqa: BLE001
        result.error = str(e)
        log.error("source.failed", name=source.name, error=str(e))

    log.info("source.done", **{
        "name": source.name,
        "fetched": result.fetched,
        "inserted": result.inserted,
        "duplicates": result.duplicates,
        "error": result.error,
    })
    return result


def _slug_from_source_name(name: str) -> str:
    """`'greenhouse:anthropic'` → `'anthropic'`. Boards have no colon → return name as-is."""
    return name.split(":", 1)[1] if ":" in name else name


def _build_company_id_lookup(conn: sqlite3.Connection) -> dict[tuple[str, str], int]:
    """Map (ats_provider, ats_slug) → company_id for fast tagging during insert."""
    return {(r["ats_provider"], r["ats_slug"]): r["id"] for r in CompanyDAO.list_active(conn)}


def build_sources_from_companies(conn: sqlite3.Connection, *, providers: set[str] | None = None,
                                  slugs: set[str] | None = None) -> list[JobSource]:
    """Instantiate ATS sources for every active company row matching the filters."""
    sources: list[JobSource] = []
    for row in CompanyDAO.list_active(conn):
        if providers and row["ats_provider"] not in providers:
            continue
        if slugs and row["ats_slug"] not in slugs:
            continue
        klass = ATS_REGISTRY.get(row["ats_provider"])
        if klass is None:
            continue                               # board provider; handled separately
        sources.append(klass(row["ats_slug"]))
    return sources


def build_board_sources(*, only: Iterable[str] | None = None) -> list[JobSource]:
    """Instantiate all board sources (or a filtered subset)."""
    names = set(only) if only else set(BOARD_REGISTRY.keys())
    sources: list[JobSource] = []
    for name in names:
        klass = BOARD_REGISTRY.get(name)
        if klass is None:
            log.warning("unknown_board", name=name)
            continue

        # Special configurations
        if name == "remoteok":
            # Filter to AI/ML-relevant tags to keep volume sane
            sources.append(klass(tag_filter=["ai", "ml", "machine learning", "llm", "python"]))
        elif name == "remotive":
            sources.append(klass(categories=["software-dev", "data"]))
        elif name == "arbeitnow":
            sources.append(klass(max_pages=3))
        else:
            sources.append(klass())
    return sources


async def run_discovery(*, providers: set[str] | None = None,
                         slugs: set[str] | None = None,
                         include_boards: bool = True,
                         only_boards: Iterable[str] | None = None) -> list[SourceResult]:
    """Orchestrate one discovery pass. Returns per-source results."""
    settings = get_settings()
    apply_migrations(settings.db_path)             # idempotent

    conn = connect(settings.db_path)
    try:
        # Make sure companies.yaml is reflected in the companies table
        seed = load_companies()
        if seed and CompanyDAO.count(conn) == 0:
            log.info("seed.companies", count=bulk_seed_companies(conn, seed))

        company_id_lookup = _build_company_id_lookup(conn)

        ats_sources = build_sources_from_companies(conn, providers=providers, slugs=slugs)
        board_sources = build_board_sources(only=only_boards) if include_boards else []
        sources = ats_sources + board_sources

        log.info("discovery.start", ats=len(ats_sources), boards=len(board_sources))

        # Bounded concurrency: 6 sources at a time. The http semaphore further caps HTTP.
        sem = asyncio.Semaphore(6)

        async def _bounded(src: JobSource) -> SourceResult:
            async with sem:
                return await _run_source(src, conn, company_id_lookup)

        results = await asyncio.gather(*(_bounded(s) for s in sources))
        return results
    finally:
        conn.close()


def summarize(results: list[SourceResult]) -> str:
    total_fetched = sum(r.fetched for r in results)
    total_inserted = sum(r.inserted for r in results)
    total_dup = sum(r.duplicates for r in results)
    errors = sum(1 for r in results if r.error)
    lines = [str(r) for r in sorted(results, key=lambda r: r.name)]
    lines.append("")
    lines.append(f"TOTAL: fetched={total_fetched}  new={total_inserted}  duplicates={total_dup}  errored_sources={errors}")
    return "\n".join(lines)
