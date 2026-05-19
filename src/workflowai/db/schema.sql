-- workflowAI SQLite schema. Idempotent: every CREATE uses IF NOT EXISTS.
-- Run via `uv run python -m workflowai.db.migrations`.

PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

-- ─────────────────────────────────────────────────────────────────────────
-- companies — ATS targets the discovery layer scrapes.
-- `tier` drives the India-onsite rule in the scoring rubric.
-- ─────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS companies (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT NOT NULL,
    ats_provider    TEXT NOT NULL CHECK (ats_provider IN
                        ('greenhouse','lever','ashby','workable','recruitee','smartrecruiters',
                         'remoteok','wwr','remotive','arbeitnow','linkedin','manual')),
    ats_slug        TEXT NOT NULL,
    tier            TEXT NOT NULL DEFAULT 'other' CHECK (tier IN
                        ('faang','big_product_global','big_product_indian',
                         'ai_native','au_general','other')),
    homepage        TEXT,
    notes           TEXT,
    active          INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(ats_provider, ats_slug)
);
CREATE INDEX IF NOT EXISTS idx_companies_tier_active ON companies(tier, active);

-- ─────────────────────────────────────────────────────────────────────────
-- jobs — discovered postings, deduped on canonical_hash
-- ─────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS jobs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source          TEXT NOT NULL,                       -- ats_provider OR 'linkedin-browser'
    source_job_id   TEXT NOT NULL,                       -- provider's id
    company_id      INTEGER REFERENCES companies(id),
    company_name    TEXT NOT NULL,                       -- denormalized for source='linkedin-browser' jobs
    title           TEXT NOT NULL,
    location        TEXT,
    country         TEXT,                                -- ISO code, populated by normalizer when possible
    remote          INTEGER,                             -- 0=onsite, 1=remote, NULL=unknown
    employment_type TEXT,
    salary_min      INTEGER,
    salary_max      INTEGER,
    salary_currency TEXT,
    description     TEXT,                                -- plain text
    description_html TEXT,
    apply_url       TEXT NOT NULL,
    easy_apply_only INTEGER NOT NULL DEFAULT 0,          -- LinkedIn jobs with no external apply link
    posted_at       TEXT,
    discovered_at   TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    canonical_hash  TEXT NOT NULL UNIQUE,                -- sha256(company|title|apply_url)
    raw_json        TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_discovered ON jobs(discovered_at DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_source ON jobs(source, source_job_id);
CREATE INDEX IF NOT EXISTS idx_jobs_country_remote ON jobs(country, remote);

-- ─────────────────────────────────────────────────────────────────────────
-- scores — per-job LLM fit scoring; one job can be rescored over time
-- ─────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS scores (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id          INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    fit_score       INTEGER NOT NULL,                    -- 0-100
    decision        TEXT NOT NULL CHECK (decision IN ('apply','skip','review')),
    reasons_json    TEXT NOT NULL,                       -- {"pros":[...], "cons":[...], "rubric_breakdown":{...}}
    model           TEXT NOT NULL,                       -- e.g. 'gpt-4o'
    prompt_tokens           INTEGER,
    completion_tokens       INTEGER,
    cached_input_tokens     INTEGER,                     -- OpenAI auto-cache hits
    scored_at       TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_scores_job ON scores(job_id, scored_at DESC);
CREATE INDEX IF NOT EXISTS idx_scores_decision ON scores(decision, scored_at DESC);

-- ─────────────────────────────────────────────────────────────────────────
-- applications — one row per attempt; status is the state machine
-- ─────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS applications (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id          INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    mode            TEXT NOT NULL CHECK (mode IN ('dry_run','live')),
    status          TEXT NOT NULL CHECK (status IN
                        ('queued','running','filled_pending_review','approved_after_review',
                         'submitted','blocked_unknown_question','failed','rejected_by_user')),
    resume_path     TEXT,
    cover_letter    TEXT,
    agent_steps_json TEXT,                               -- browser-use history dump
    screenshot_dir  TEXT,
    confirmation_text TEXT,                              -- post-submit confirmation page text
    error           TEXT,
    llm_cost_usd    REAL,
    started_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished_at     TEXT
);
CREATE INDEX IF NOT EXISTS idx_apps_status ON applications(status, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_apps_job_mode ON applications(job_id, mode);

-- ─────────────────────────────────────────────────────────────────────────
-- responses — recruiter replies, populated by response_watcher (Phase 5)
-- ─────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS responses (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id  INTEGER REFERENCES applications(id) ON DELETE SET NULL,
    source          TEXT NOT NULL DEFAULT 'manual',      -- where it was logged from
    external_id     TEXT UNIQUE,                         -- email message id, etc.
    from_addr       TEXT,
    subject         TEXT,
    snippet         TEXT,
    classification  TEXT CHECK (classification IN
                        ('rejection','screening_request','interview_invite','offer','autoreply','other')),
    received_at     TEXT,
    full_body       TEXT
);
CREATE INDEX IF NOT EXISTS idx_responses_app ON responses(application_id, received_at DESC);

-- ─────────────────────────────────────────────────────────────────────────
-- question_bank — answers learned per session, reused next time
-- ─────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS question_bank (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    question_signature   TEXT NOT NULL UNIQUE,           -- lowercased, stop-word-stripped
    question_text        TEXT NOT NULL,
    answer               TEXT NOT NULL,
    source               TEXT NOT NULL CHECK (source IN ('profile','user_telegram_reply','llm_inferred')),
    confidence           REAL NOT NULL DEFAULT 1.0,
    uses                 INTEGER NOT NULL DEFAULT 0,
    last_used_at         TEXT,
    created_at           TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- ─────────────────────────────────────────────────────────────────────────
-- linkedin_rate_limit — daily counters for the discovery agent's hard caps
-- ─────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS linkedin_rate_limit (
    day                  TEXT PRIMARY KEY,               -- ISO date 'YYYY-MM-DD'
    search_queries       INTEGER NOT NULL DEFAULT 0,
    jobs_scraped         INTEGER NOT NULL DEFAULT 0,
    paused_until         TEXT                            -- if checkpoint detected
);

-- ─────────────────────────────────────────────────────────────────────────
-- schema_version — single-row table for migration tracking
-- ─────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS schema_version (
    version  INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
INSERT OR IGNORE INTO schema_version (version) VALUES (1);
