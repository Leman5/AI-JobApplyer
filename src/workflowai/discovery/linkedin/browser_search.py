"""LinkedIn browser discovery — once-daily browser-use agent on linkedin.com/jobs/search/.

Uses the user's logged-in main account (cookies from `data/chrome-profile/`).
Hard rate-capped: max 3 search-URL navigations and 50 job-card scrapes per calendar
day (see rate_limits.py). Headed Chrome only — never headless.

Strategy: one Agent run per query. The Agent navigates to the search URL, scrolls
through visible cards, and for each calls `record_linkedin_job(...)` — a custom
tool that inserts directly into the jobs table. Tool-driven extraction keeps the
LLM output structured and bounded.

On any login-wall / CAPTCHA / checkpoint detection, the agent calls
`ask_user_question` (existing tool) AND we trigger a 7-day pause on the rate
limit row, so the next daily run won't even try.
"""

from __future__ import annotations

import asyncio
import json
import random
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import structlog
from browser_use import Agent

from workflowai.apply.browser_factory import build_browser_session
from workflowai.apply.llm import ThrottledChatOpenAI
from workflowai.apply.tools import ApplyContext, set_apply_context
from workflowai.config import get_settings, load_profile
from workflowai.db.dao import JobDAO, connect
from workflowai.db.migrations import apply_migrations
from workflowai.discovery.linkedin.queries import LinkedInQuery, build_queries
from workflowai.discovery.linkedin.rate_limits import (
    DAILY_JOBS_CAP,
    DAILY_SEARCHES_CAP,
    can_run_linkedin_today,
    record_jobs_scraped,
    record_search,
    trigger_checkpoint_pause,
)
from workflowai.discovery.linkedin.tools import linkedin_tools, set_linkedin_context, LinkedInScrapeContext
from workflowai.utils.hashing import canonical_job_hash

log = structlog.get_logger(__name__)


@dataclass
class LinkedInRunResult:
    queries_attempted: int = 0
    queries_completed: int = 0
    jobs_inserted: int = 0
    jobs_skipped_dup: int = 0
    paused: bool = False
    pause_reason: str = ""
    errors: list[str] = field(default_factory=list)

    def __str__(self) -> str:
        return (
            f"LinkedIn discovery:\n"
            f"  queries:        {self.queries_completed}/{self.queries_attempted}\n"
            f"  jobs inserted:  {self.jobs_inserted}\n"
            f"  duplicates:     {self.jobs_skipped_dup}\n"
            f"  paused:         {self.paused} {self.pause_reason}\n"
            f"  errors:         {len(self.errors)}"
        )


def _build_task(query: LinkedInQuery, jobs_remaining: int) -> str:
    """Natural-language task for one search query. Bounded by jobs_remaining so
    we never blow through the daily 50-job cap mid-run."""
    return f"""You are scraping LinkedIn job search results for AI engineer roles.

URL: {query.url}
Country target: {query.country}  (this becomes the `country` tag on scraped jobs)
Max jobs to record this run: {jobs_remaining}

Instructions:
1. Navigate to the URL above.
2. Wait for the job results list to render. LinkedIn shows ~25 cards per page.
3. For each visible job card (scroll if needed, slowly), call
   `record_linkedin_job` with these args:
      - title:        the job title from the card
      - company:      company name from the card
      - location:     location string as shown ("Sydney, NSW" / "Remote" / etc.)
      - posted_age:   "2 days ago", "1 week ago", etc.
      - linkedin_url: the canonical https://www.linkedin.com/jobs/view/NNNN URL
      - easy_apply_only: True if the card shows the "Easy Apply" badge AND no
                         external apply link is visible. False if you see
                         "Apply on company website" or similar.
      - country:      "{query.country}"
      - description_preview: optional short blurb if you see one in the card

4. STOP recording jobs once you've called record_linkedin_job {jobs_remaining} times.
   Each call counts — don't go over.

5. Behavior on edge cases — call `ask_user_question` and STOP for any of:
   - LinkedIn shows a login wall / "Sign in" prompt
   - A CAPTCHA / "verify you're human" page appears
   - A "We've restricted your search" or "Unusual activity" message
   - The page won't load after 30s
   In all these cases your message to the user should start with "LinkedIn-checkpoint:"
   so the rate-limit system can detect it and pause discovery for 7 days.

6. NEVER click "Apply" on any job. NEVER send connection requests or messages.
   NEVER visit any URL outside linkedin.com/jobs.

7. When done, call `save_screenshot(label='linkedin_done')` and finish.

Pace: take 5-12 seconds between scrolls/clicks. Don't rush — this should look
like a human browsing, not a script.
"""


async def run_linkedin_discovery(*, headless: bool = False,
                                   apply_jitter: bool = True) -> LinkedInRunResult:
    """Main entry. Returns a result summary; does not raise on per-query errors."""
    settings = get_settings()
    apply_migrations(settings.db_path)
    profile = load_profile()
    result = LinkedInRunResult()

    if not settings.openai_api_key:
        raise RuntimeError("OPENAI_API_KEY missing from .env")

    # ─── 1. rate-limit gate ─────────────────────────────────────────────
    with connect(settings.db_path) as conn:
        verdict = can_run_linkedin_today(conn)
    if not verdict.can_run:
        log.info("linkedin.skipped", reason=verdict.reason,
                  searches_used=verdict.searches_used, jobs_used=verdict.jobs_used)
        result.paused = True
        result.pause_reason = verdict.reason
        return result

    # ─── 2. build queries ───────────────────────────────────────────────
    queries = build_queries(profile)
    # Cap by remaining search budget today
    queries = queries[:verdict.searches_remaining]
    if not queries:
        result.paused = True
        result.pause_reason = "no_queries_within_budget"
        return result

    # ─── 3. one Agent run per query (sequential — the throttle would serialize anyway) ─
    llm = ThrottledChatOpenAI(model="gpt-4o", api_key=settings.openai_api_key, temperature=0.0)

    for query in queries:
        result.queries_attempted += 1

        # Check remaining job cap before each query
        with connect(settings.db_path) as conn:
            verdict = can_run_linkedin_today(conn)
        if not verdict.can_run or verdict.jobs_remaining <= 0:
            log.info("linkedin.budget_exhausted_mid_run", remaining=verdict.jobs_remaining)
            break

        jobs_remaining = verdict.jobs_remaining
        task = _build_task(query, jobs_remaining)

        # Per-query scrape context — separate from ApplyContext used by form-filler
        scrape_ctx = LinkedInScrapeContext(
            country=query.country,
            cap_for_run=jobs_remaining,
            jobs_inserted_this_run=0,
            screenshot_dir=settings.screenshots_dir / "linkedin" / f"{query.label}_{int(datetime.now(timezone.utc).timestamp())}",
        )
        scrape_ctx.screenshot_dir.mkdir(parents=True, exist_ok=True)
        set_linkedin_context(scrape_ctx)

        # The save_screenshot/ask_user_question tools use ApplyContext under the
        # hood. Wire a stub one so they don't crash.
        stub_apply_ctx = ApplyContext(
            application_id=-1,
            job_title=f"LinkedIn discovery {query.label}",
            company_name="(linkedin browser)",
            screenshot_dir=scrape_ctx.screenshot_dir,
            mode="dry_run",
        )
        set_apply_context(stub_apply_ctx)

        # Jitter between query starts so the timing pattern isn't perfectly periodic
        if apply_jitter and result.queries_attempted > 1:
            wait = random.uniform(5, 12)
            log.info("linkedin.inter_query_jitter", seconds=round(wait, 1))
            await asyncio.sleep(wait)

        browser_session = build_browser_session(headless=headless)

        with connect(settings.db_path) as conn:
            record_search(conn)

        log.info("linkedin.query_start", label=query.label, url=query.url,
                  jobs_remaining=jobs_remaining)

        try:
            agent = Agent(
                task=task,
                llm=llm,
                browser_session=browser_session,
                tools=linkedin_tools,
                max_failures=3,
                step_timeout=180,
                use_vision=True,
                # Phase 6: skip judge pass — same rationale as apply runner.
                use_judge=False,
            )
            await agent.run(max_steps=settings.max_steps_per_application)
            result.queries_completed += 1

            # Was the agent checkpoint-paused mid-run? Check the rate-limit row.
            with connect(settings.db_path) as conn:
                v = can_run_linkedin_today(conn)
                if v.paused_until:
                    result.paused = True
                    result.pause_reason = f"checkpoint_detected:{v.paused_until}"
                    log.warning("linkedin.checkpoint_detected", paused_until=v.paused_until)
                    break
        except Exception as e:                          # noqa: BLE001
            err = str(e)
            log.error("linkedin.query_failed", label=query.label, error=err)
            result.errors.append(f"{query.label}: {err}")
        finally:
            # browser-use 0.11+ uses stop()/kill() on BrowserSession (no .close()).
            for attempt_name in ("stop", "kill"):
                method = getattr(browser_session, attempt_name, None)
                if method is None:
                    continue
                try:
                    result_call = method()
                    if asyncio.iscoroutine(result_call):
                        await result_call
                    break
                except Exception:                       # noqa: BLE001
                    continue
            result.jobs_inserted += scrape_ctx.jobs_inserted_this_run
            result.jobs_skipped_dup += scrape_ctx.duplicates_this_run

    log.info("linkedin.done", **{
        "queries_completed": result.queries_completed,
        "jobs_inserted": result.jobs_inserted,
        "duplicates": result.jobs_skipped_dup,
        "paused": result.paused,
    })
    return result
