"""CLI entry: `uv run python -m workflowai.pipelines.linkedin_discover_cmd`

Runs the LinkedIn browser-discovery agent once. Scheduled daily at 09:00 IST.

Hard caps (enforced by `discovery.linkedin.rate_limits`):
  - max 3 search-URL navigations per day
  - max 50 jobs scraped per day
  - paused for 7 days on any checkpoint detection
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from workflowai.config import get_settings
from workflowai.discovery.linkedin.browser_search import run_linkedin_discovery
from workflowai.logging_setup import setup_logging


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="linkedin-discover", description=__doc__)
    p.add_argument("--headless", action="store_true",
                    help="headless Chrome (NOT recommended — LinkedIn detects)")
    p.add_argument("--no-jitter", action="store_true",
                    help="skip the 5-12s random delay between queries (test only)")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    settings = get_settings()
    setup_logging(level=settings.log_level, logs_dir=settings.logs_dir)

    # Phase 6 off-switch: respect linkedin_enabled flag from Settings.
    # Lets the Task Scheduler entry stay registered so a single env-var flip
    # (WORKFLOWAI_LINKEDIN_ENABLED=true) re-activates discovery without
    # re-registering the cron entry.
    if not settings.linkedin_enabled:
        print(
            "LinkedIn discovery disabled. Set WORKFLOWAI_LINKEDIN_ENABLED=true "
            "in .env to re-enable. (Tier 1 ATS APIs continue running.)"
        )
        return 0

    result = asyncio.run(run_linkedin_discovery(
        headless=args.headless,
        apply_jitter=not args.no_jitter,
    ))
    print(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
