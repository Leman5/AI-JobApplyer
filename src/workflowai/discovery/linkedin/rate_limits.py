"""Hard caps on the LinkedIn browser-discovery agent. User's main account is
in play; conservative limits keep the activity indistinguishable from "scrolling
LinkedIn on lunch break."
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from workflowai.db.dao import LinkedInRateLimitDAO

# Hard caps — do NOT loosen without a reason.
DAILY_SEARCHES_CAP = 3                              # max distinct search-URL navigations per day
DAILY_JOBS_CAP = 50                                 # max job rows inserted from LinkedIn per day
CHECKPOINT_PAUSE_DAYS = 7                           # how long to halt on detection signals


@dataclass
class RateVerdict:
    can_run: bool
    reason: str = ""
    searches_used: int = 0
    jobs_used: int = 0
    paused_until: str | None = None

    @property
    def searches_remaining(self) -> int:
        return max(0, DAILY_SEARCHES_CAP - self.searches_used)

    @property
    def jobs_remaining(self) -> int:
        return max(0, DAILY_JOBS_CAP - self.jobs_used)


def can_run_linkedin_today(conn: sqlite3.Connection) -> RateVerdict:
    """Read today's row from linkedin_rate_limit and decide whether the discovery
    agent should run. Touches DB but does NOT increment — that happens after
    successful actions inside browser_search.py."""
    row = LinkedInRateLimitDAO.get_today(conn)
    searches = int(row["search_queries"])
    jobs = int(row["jobs_scraped"])
    paused_until = row["paused_until"]

    if paused_until:
        # Pause window active — refuse to run
        return RateVerdict(
            can_run=False,
            reason=f"paused_until_{paused_until}",
            searches_used=searches,
            jobs_used=jobs,
            paused_until=paused_until,
        )

    if searches >= DAILY_SEARCHES_CAP:
        return RateVerdict(
            can_run=False,
            reason=f"daily_search_cap_reached_{searches}/{DAILY_SEARCHES_CAP}",
            searches_used=searches,
            jobs_used=jobs,
        )

    if jobs >= DAILY_JOBS_CAP:
        return RateVerdict(
            can_run=False,
            reason=f"daily_job_cap_reached_{jobs}/{DAILY_JOBS_CAP}",
            searches_used=searches,
            jobs_used=jobs,
        )

    return RateVerdict(
        can_run=True,
        searches_used=searches,
        jobs_used=jobs,
    )


def record_search(conn: sqlite3.Connection) -> None:
    """Increment today's search counter by 1."""
    LinkedInRateLimitDAO.increment(conn, search_queries=1)


def record_jobs_scraped(conn: sqlite3.Connection, n: int) -> None:
    """Add `n` to today's scraped-jobs counter."""
    if n > 0:
        LinkedInRateLimitDAO.increment(conn, jobs_scraped=n)


def trigger_checkpoint_pause(conn: sqlite3.Connection,
                              *, days: int = CHECKPOINT_PAUSE_DAYS) -> None:
    """Halt LinkedIn discovery for N days when we detect a checkpoint / login
    wall / suspicious-activity prompt. Called by the agent's `ask_user_question`
    handler when it sees those signals."""
    LinkedInRateLimitDAO.pause_for_days(conn, days)
