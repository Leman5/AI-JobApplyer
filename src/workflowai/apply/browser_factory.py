"""Build a browser-use BrowserSession with the persistent Chrome profile and
allowed_domains restricted to known job-application surfaces.

Real Chrome + residential IP + persistent logged-in sessions is the entire
reason this approach can survive on LinkedIn/Workday/etc. without getting
flagged as a bot.
"""

from __future__ import annotations

from pathlib import Path

import structlog
from browser_use.browser import BrowserSession

from workflowai.config import get_settings

log = structlog.get_logger(__name__)

# Restrict the agent to known job-application domains. Cheap insurance against
# the LLM wandering into unrelated pages (random search results, social media, etc).
DEFAULT_ALLOWED_DOMAINS: list[str] = [
    # ATS hosts
    "*.greenhouse.io",
    "boards.greenhouse.io",
    "*.lever.co",
    "*.ashbyhq.com",
    "*.workable.com",
    "*.recruitee.com",
    "*.smartrecruiters.com",
    # Workday subdomains
    "*.myworkdayjobs.com",
    "*.wd1.myworkdayjobs.com",
    "*.wd2.myworkdayjobs.com",
    "*.wd3.myworkdayjobs.com",
    "*.wd5.myworkdayjobs.com",
    # Career site portals seen in postings
    "*.icims.com",
    "*.taleo.net",
    "*.successfactors.com",
    "*.eightfold.ai",
    # Discovery / login (read-only in Phase 4, used in Phase 5 LinkedIn discovery)
    "*.linkedin.com",
    "*.seek.com.au",
    # Common direct-apply hosts
    "*.remoteok.com",
    "*.weworkremotely.com",
    "*.remotive.com",
    "*.arbeitnow.com",
    "*.wellfound.com",
]


def build_browser_session(*, headless: bool = False,
                          extra_allowed_domains: list[str] | None = None,
                          user_data_dir: Path | str | None = None) -> BrowserSession:
    """Build a configured BrowserSession ready for the Agent.

    - `channel='chrome'` → real Chrome (not Chromium), the single biggest
      anti-fingerprinting win.
    - `user_data_dir` → persistent profile; once you log into LinkedIn etc.
      with `install_chrome_profile.ps1`, sessions persist across runs.
    - `accept_downloads=True` so the agent can download confirmation PDFs.
    """
    settings = get_settings()
    user_data_dir = Path(user_data_dir) if user_data_dir else settings.chrome_profile_dir
    user_data_dir.mkdir(parents=True, exist_ok=True)

    downloads_dir = settings.chrome_profile_dir.parent / "downloads"
    downloads_dir.mkdir(parents=True, exist_ok=True)

    allowed = list(DEFAULT_ALLOWED_DOMAINS)
    if extra_allowed_domains:
        allowed.extend(extra_allowed_domains)

    log.info("browser.session.build", user_data_dir=str(user_data_dir),
              headless=headless, allowed_domain_count=len(allowed))

    return BrowserSession(
        user_data_dir=str(user_data_dir),
        profile_directory="Default",
        channel="chrome",                                # real Chrome
        headless=headless,
        viewport={"width": 1440, "height": 900},
        accept_downloads=True,
        downloads_path=str(downloads_dir),
        allowed_domains=allowed,
        # Use generous wait — LLM steps are throttled to 20s anyway so page load
        # speed isn't the bottleneck. Better to wait fully than to act on a half-
        # rendered form.
        wait_between_actions=1.0,
        wait_for_network_idle_page_load_time=2.5,
    )
