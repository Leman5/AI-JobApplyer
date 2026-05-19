"""CLI entry: `uv run python -m workflowai.pipelines.responses_cmd`

Polls Gmail for recruiter responses, classifies new messages, stores them in the
`responses` table, and pings Telegram on interview_invite / offer / screening_request.

Scheduled every 6 hours via Task Scheduler.

Flags:
  --days N         only look at messages from the last N days (default 7).
  --max N          max messages to fetch in this run (default 50).
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from workflowai.config import get_settings
from workflowai.logging_setup import setup_logging
from workflowai.notifications.response_watcher import run_response_watcher


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="responses", description=__doc__)
    p.add_argument("--days", type=int, default=7,
                    help="look back N days in Gmail (default 7)")
    p.add_argument("--max", type=int, default=50,
                    help="max messages to fetch (default 50)")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    settings = get_settings()
    setup_logging(level=settings.log_level, logs_dir=settings.logs_dir)

    result = asyncio.run(run_response_watcher(days=args.days, max_messages=args.max))
    print(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
