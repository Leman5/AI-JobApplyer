"""Custom browser-use tools for the LinkedIn discovery agent.

Separate `Tools()` instance from `apply/tools.py` so the apply agent doesn't get
`record_linkedin_job` injected (it'd be a footgun if it tried to call it).

NOTE: as with apply/tools.py, this file deliberately does NOT use
`from __future__ import annotations` — browser-use's @tools.action decorator
inspects annotations at runtime to detect injected special params.
"""

import contextvars
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import structlog
from browser_use.browser import BrowserSession
from browser_use.tools.service import Tools

from workflowai.apply.tools import save_screenshot, ask_user_question, get_ctx as get_apply_ctx
from workflowai.config import get_settings
from workflowai.db.dao import CompanyDAO, JobDAO, connect
from workflowai.discovery.linkedin.rate_limits import (
    record_jobs_scraped,
    trigger_checkpoint_pause,
)
from workflowai.utils.hashing import canonical_job_hash

log = structlog.get_logger(__name__)


@dataclass
class LinkedInScrapeContext:
    """Per-run context for the LinkedIn discovery agent. Set by browser_search.py
    before each Agent.run() and read by `record_linkedin_job` to enforce the
    per-run job cap and tag scraped rows correctly."""
    country: str                                    # 'AU' or 'IN'
    cap_for_run: int                                # max records this single agent run can insert
    jobs_inserted_this_run: int = 0
    duplicates_this_run: int = 0
    screenshot_dir: Path = Path("data/screenshots/linkedin")


_lk_ctx: contextvars.ContextVar[Optional[LinkedInScrapeContext]] = contextvars.ContextVar(
    "workflowai_linkedin_context", default=None,
)


def get_linkedin_ctx() -> LinkedInScrapeContext:
    c = _lk_ctx.get()
    if c is None:
        raise RuntimeError(
            "LinkedInScrapeContext not set — set_linkedin_context() must be called by browser_search.py"
        )
    return c


def set_linkedin_context(ctx: LinkedInScrapeContext) -> None:
    _lk_ctx.set(ctx)


# ─── tools instance ────────────────────────────────────────────────────────
linkedin_tools = Tools()

# Re-register the shared `save_screenshot` / `ask_user_question` actions on this
# new Tools instance. They were decorated on `apply.tools.tools` — to also be
# available on linkedin_tools we register them again here as plain functions.
# We use slightly different descriptions so the LLM understands the context.

# Bonus: register a special checkpoint-detecting wrapper around ask_user_question.

@linkedin_tools.action(
    description=(
        "Pause the LinkedIn discovery agent, screenshot, and ping the user via "
        "Telegram. Call this when LinkedIn shows a login wall, CAPTCHA, "
        "'restricted search' message, or any verification prompt. If your message "
        "starts with 'LinkedIn-checkpoint:', discovery will be automatically paused "
        "for 7 days."
    ),
)
async def ask_user_question_linkedin(question: str, browser_session: BrowserSession) -> str:
    """Wraps the existing ask_user_question but also triggers the checkpoint pause
    when the LLM signals one via the 'LinkedIn-checkpoint:' prefix."""
    if question.lower().startswith("linkedin-checkpoint:"):
        settings = get_settings()
        with connect(settings.db_path) as conn:
            trigger_checkpoint_pause(conn)
        log.warning("linkedin.checkpoint_paused_via_tool",
                     question_preview=question[:200])
    # Defer to the regular ask_user_question (which screenshots + sends Telegram)
    return await ask_user_question(question=question, browser_session=browser_session)


# Re-register save_screenshot on this Tools instance too (it lives on apply_tools)
@linkedin_tools.action(
    description=(
        "Save a screenshot of the current LinkedIn page. Use this at the start "
        "(to verify search results loaded) and at the end of the run."
    ),
)
async def save_screenshot_linkedin(label: str, browser_session: BrowserSession) -> str:
    return await save_screenshot(label=label, browser_session=browser_session)


# Match both /jobs/view/NNN and /comm/jobs/view/NNN (the latter appears in
# LinkedIn email-alert / tracking redirect URLs).
_LINKEDIN_VIEW_RE = re.compile(r"linkedin\.com/(?:comm/)?jobs/view/(\d+)", re.IGNORECASE)


def _extract_linkedin_job_id(url: str) -> str | None:
    """Pull the canonical numeric job id from any LinkedIn job URL variant."""
    if not url:
        return None
    m = _LINKEDIN_VIEW_RE.search(url)
    return m.group(1) if m else None


def _parse_posted_age_to_iso(posted_age: str) -> str | None:
    """Convert '2 days ago' / '1 week ago' / '3 hours ago' to an ISO timestamp.
    Best-effort — LinkedIn's strings vary by locale."""
    if not posted_age:
        return None
    s = posted_age.lower().strip()
    now = datetime.now(timezone.utc)
    # Pattern: "N (hour|day|week|month)s? ago"
    m = re.match(r"(\d+)\s+(hour|minute|day|week|month)s?\s+ago", s)
    if not m:
        if "yesterday" in s:
            from datetime import timedelta
            return (now - timedelta(days=1)).isoformat(timespec="seconds")
        if "just now" in s or "now" in s:
            return now.isoformat(timespec="seconds")
        return None
    n = int(m.group(1))
    unit = m.group(2)
    from datetime import timedelta
    delta = {
        "minute": timedelta(minutes=n),
        "hour": timedelta(hours=n),
        "day": timedelta(days=n),
        "week": timedelta(weeks=n),
        "month": timedelta(days=n * 30),
    }.get(unit)
    if not delta:
        return None
    return (now - delta).isoformat(timespec="seconds")


@linkedin_tools.action(
    description=(
        "Record one LinkedIn job into the workflowAI database. Call once per "
        "visible job card. Returns 'OK' on insert, 'DUPLICATE' if the job is "
        "already in the DB (still counts toward run total), or 'CAP_REACHED' "
        "if we've hit the per-run limit (STOP recording after this)."
    ),
)
async def record_linkedin_job(
    title: str,
    company: str,
    location: str,
    linkedin_url: str,
    country: str,
    posted_age: str = "",
    easy_apply_only: bool = False,
    description_preview: str = "",
) -> str:
    """Insert one job row. Enforces per-run cap and per-day cap; updates
    LinkedInScrapeContext counters."""
    ctx = get_linkedin_ctx()

    # Per-run cap check (the daily cap is enforced in the DB layer separately)
    if ctx.jobs_inserted_this_run >= ctx.cap_for_run:
        return f"CAP_REACHED: already recorded {ctx.jobs_inserted_this_run} of {ctx.cap_for_run} for this run"

    # Sanitize inputs
    title = (title or "").strip()
    company = (company or "").strip()
    if not title or not company or not linkedin_url:
        return "ERROR: title, company, and linkedin_url are required"

    linkedin_job_id = _extract_linkedin_job_id(linkedin_url) or linkedin_url
    apply_url = linkedin_url.strip()
    settings = get_settings()
    posted_at = _parse_posted_age_to_iso(posted_age)

    canonical = canonical_job_hash(
        company=company, title=title, apply_url=apply_url,
    )

    # Try to map company to companies table (for tier resolution downstream)
    company_id = None
    with connect(settings.db_path) as conn:
        rows = conn.execute(
            "SELECT id FROM companies WHERE LOWER(name) = LOWER(?) LIMIT 1",
            (company,),
        ).fetchone()
        if rows:
            company_id = rows[0]

        # Detect onsite vs remote from location string (best-effort)
        loc_lower = (location or "").lower()
        if "remote" in loc_lower or "anywhere" in loc_lower:
            remote = 1
        elif "hybrid" in loc_lower or "on-site" in loc_lower or "onsite" in loc_lower:
            remote = 0
        else:
            remote = None

        inserted_id = JobDAO.insert(
            conn,
            source="linkedin-browser",
            source_job_id=linkedin_job_id,
            company_id=company_id,
            company_name=company,
            title=title,
            location=location or None,
            country=country or None,
            remote=remote,
            description=description_preview or None,
            apply_url=apply_url,
            easy_apply_only=1 if easy_apply_only else 0,
            posted_at=posted_at,
            canonical_hash=canonical,
            raw_json={"source": "linkedin-browser", "posted_age": posted_age},
        )

        if inserted_id is None:
            ctx.duplicates_this_run += 1
            log.info("linkedin.record.duplicate", title=title, company=company)
            return "DUPLICATE"

        # Increment daily counters
        record_jobs_scraped(conn, 1)

    ctx.jobs_inserted_this_run += 1
    log.info("linkedin.record.inserted", title=title, company=company,
              country=country, easy_apply=easy_apply_only,
              run_total=ctx.jobs_inserted_this_run)
    return "OK"
