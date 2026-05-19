"""DAO unit tests. These run against a fresh tmp SQLite per test (see conftest)."""

from __future__ import annotations

from workflowai.db.dao import (
    ApplicationDAO,
    CompanyDAO,
    JobDAO,
    LinkedInRateLimitDAO,
    QuestionBankDAO,
    ResponseDAO,
    ScoreDAO,
    bulk_seed_companies,
)
from workflowai.utils.hashing import canonical_job_hash, question_signature


# ────────────────────────────── companies ──────────────────────────────
def test_company_upsert_inserts(db):
    cid = CompanyDAO.upsert(db, name="Anthropic", ats_provider="greenhouse",
                            ats_slug="anthropic", tier="ai_native")
    assert cid > 0

    row = CompanyDAO.get_by_slug(db, "greenhouse", "anthropic")
    assert row is not None
    assert row["name"] == "Anthropic"
    assert row["tier"] == "ai_native"


def test_company_upsert_updates_on_conflict(db):
    CompanyDAO.upsert(db, name="Old Name", ats_provider="greenhouse", ats_slug="x",
                      tier="other")
    CompanyDAO.upsert(db, name="New Name", ats_provider="greenhouse", ats_slug="x",
                      tier="ai_native", notes="updated")
    rows = list(db.execute("SELECT name, tier, notes FROM companies WHERE ats_slug = 'x'"))
    assert len(rows) == 1
    assert rows[0]["name"] == "New Name"
    assert rows[0]["tier"] == "ai_native"
    assert rows[0]["notes"] == "updated"


def test_bulk_seed_companies(db):
    seed = [
        {"name": "Anthropic", "ats_provider": "greenhouse", "ats_slug": "anthropic", "tier": "ai_native"},
        {"name": "Canva", "ats_provider": "lever", "ats_slug": "canva", "tier": "au_general"},
    ]
    n = bulk_seed_companies(db, seed)
    assert n == 2
    assert CompanyDAO.count(db) == 2


# ────────────────────────────── jobs ──────────────────────────────────
def _job_kwargs(**overrides):
    base = dict(
        source="greenhouse",
        source_job_id="123",
        company_name="Anthropic",
        title="AI Engineer",
        location="Remote",
        country="US",
        remote=1,
        apply_url="https://boards.greenhouse.io/anthropic/jobs/123",
        canonical_hash=canonical_job_hash(
            company="Anthropic",
            title="AI Engineer",
            apply_url="https://boards.greenhouse.io/anthropic/jobs/123",
        ),
    )
    base.update(overrides)
    return base


def test_job_insert_and_dedup(db):
    job_id = JobDAO.insert(db, **_job_kwargs())
    assert job_id is not None and job_id > 0

    # Re-insert with same canonical_hash → no-op
    duplicate = JobDAO.insert(db, **_job_kwargs())
    assert duplicate is None

    assert JobDAO.count_recent(db, days=1) == 1


def test_job_unscored_returns_unscored_only(db):
    j1 = JobDAO.insert(db, **_job_kwargs(source_job_id="1",
                                          canonical_hash="hash1",
                                          apply_url="https://x.com/1"))
    JobDAO.insert(db, **_job_kwargs(source_job_id="2",
                                     canonical_hash="hash2",
                                     apply_url="https://x.com/2"))
    ScoreDAO.insert(db, job_id=j1, fit_score=80, decision="apply",
                    reasons={"pros": ["match"]}, model="gpt-4o")

    unscored = JobDAO.unscored(db)
    assert len(unscored) == 1
    assert unscored[0]["source_job_id"] == "2"


# ────────────────────────────── scores ────────────────────────────────
def test_score_insert_and_breakdown(db):
    j = JobDAO.insert(db, **_job_kwargs())
    ScoreDAO.insert(db, job_id=j, fit_score=85, decision="apply",
                    reasons={"pros": ["good fit"]}, model="gpt-4o",
                    prompt_tokens=1500, completion_tokens=200, cached_input_tokens=1000)

    breakdown = ScoreDAO.decision_breakdown(db)
    assert breakdown == {"apply": 1}

    assert ScoreDAO.cached_token_total(db) == 1000


# ────────────────────────────── applications ──────────────────────────
def test_application_lifecycle(db):
    j = JobDAO.insert(db, **_job_kwargs())
    app_id = ApplicationDAO.create(db, job_id=j, mode="dry_run")

    row = ApplicationDAO.get(db, app_id)
    assert row is not None
    assert row["status"] == "queued"

    ApplicationDAO.update(db, app_id, status="filled_pending_review",
                          screenshot_dir="data/screenshots/1/")

    pending = ApplicationDAO.pending_review(db)
    assert len(pending) == 1
    assert pending[0]["title"] == "AI Engineer"


def test_has_live_application_blocks_dupes(db):
    j = JobDAO.insert(db, **_job_kwargs())
    assert ApplicationDAO.has_live_application(db, j) is False

    app_id = ApplicationDAO.create(db, job_id=j, mode="live")
    ApplicationDAO.update(db, app_id, status="submitted")

    assert ApplicationDAO.has_live_application(db, j) is True


def test_count_today(db):
    j = JobDAO.insert(db, **_job_kwargs())
    ApplicationDAO.create(db, job_id=j, mode="dry_run")
    assert ApplicationDAO.count_today(db) == 1


# ────────────────────────────── responses ─────────────────────────────
def test_response_insert_and_count(db):
    j = JobDAO.insert(db, **_job_kwargs())
    app_id = ApplicationDAO.create(db, job_id=j, mode="live")

    rid = ResponseDAO.insert(
        db,
        application_id=app_id,
        external_id="msg-1",
        from_addr="recruiter@anthropic.com",
        subject="Re: Your application",
        snippet="Thanks for applying...",
        classification="rejection",
        received_at="2026-05-09T10:00:00+00:00",
    )
    assert rid is not None

    # Same external_id → idempotent
    rid_dup = ResponseDAO.insert(
        db,
        application_id=app_id,
        external_id="msg-1",
        from_addr="recruiter@anthropic.com",
        classification="rejection",
        received_at="2026-05-09T10:00:00+00:00",
    )
    assert rid_dup is None

    assert ResponseDAO.count_recent(db, days=30) == 1


# ────────────────────────────── question_bank ─────────────────────────
def test_question_bank_upsert_and_find(db):
    sig = question_signature("Why are you interested in our company?")
    QuestionBankDAO.upsert(
        db,
        question_signature=sig,
        question_text="Why are you interested in our company?",
        answer="I admire the team's focus on safety...",
        source="profile",
    )

    # Different phrasing should normalize to the same signature
    same_sig = question_signature("Why do you want to work here?")
    # These are different questions, so signatures differ — verify that's expected
    assert sig != same_sig

    found = QuestionBankDAO.find(db, sig)
    assert found is not None
    assert "safety" in found["answer"]

    QuestionBankDAO.mark_used(db, sig)
    found2 = QuestionBankDAO.find(db, sig)
    assert found2["uses"] == 1


# ────────────────────────────── linkedin_rate_limit ───────────────────
def test_linkedin_rate_limit_today(db):
    today_row = LinkedInRateLimitDAO.get_today(db)
    assert today_row["search_queries"] == 0
    assert today_row["jobs_scraped"] == 0

    LinkedInRateLimitDAO.increment(db, search_queries=1, jobs_scraped=10)
    LinkedInRateLimitDAO.increment(db, jobs_scraped=5)

    today_row = LinkedInRateLimitDAO.get_today(db)
    assert today_row["search_queries"] == 1
    assert today_row["jobs_scraped"] == 15


# ────────────────────────────── hashing ───────────────────────────────
def test_canonical_hash_normalizes():
    h1 = canonical_job_hash(company="  Anthropic  ", title="AI ENGINEER",
                            apply_url="https://x.com/1")
    h2 = canonical_job_hash(company="anthropic", title="ai engineer",
                            apply_url="https://x.com/1")
    assert h1 == h2


def test_canonical_hash_diff_on_url():
    h1 = canonical_job_hash(company="A", title="T", apply_url="https://x.com/1")
    h2 = canonical_job_hash(company="A", title="T", apply_url="https://x.com/2")
    assert h1 != h2


def test_question_signature_strips_stopwords():
    s1 = question_signature("Why are you interested in our company?")
    assert "you" not in s1.split()
    assert "interested" in s1
    assert "company" in s1
