"""CLI entry: `uv run python -m workflowai.pipelines.discover_cmd`

Default: hit every active company in companies.yaml across all 6 ATS providers,
plus all 4 boards (RemoteOK / WWR / Remotive / Arbeitnow).

Filters:
  --provider greenhouse,lever         only certain ATS providers
  --slug anthropic,openai             only certain company slugs
  --boards remoteok,remotive          only certain boards (default: all)
  --no-boards                         skip boards entirely (ATS only)
  --no-ats                            skip ATS (boards only)
  --once                              alias for "run and print summary, exit"
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from workflowai.config import get_settings
from workflowai.discovery.orchestrator import run_discovery, summarize
from workflowai.logging_setup import setup_logging


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="discover", description=__doc__)
    p.add_argument("--provider", help="comma-sep ATS providers", default="")
    p.add_argument("--slug", help="comma-sep company slugs", default="")
    p.add_argument("--boards", help="comma-sep board names", default="")
    p.add_argument("--no-boards", action="store_true", help="skip boards entirely")
    p.add_argument("--no-ats", action="store_true", help="skip ATS entirely")
    p.add_argument("--once", action="store_true", help="(default behavior) run once and exit")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    settings = get_settings()
    setup_logging(level=settings.log_level, logs_dir=settings.logs_dir)

    providers = {s.strip() for s in args.provider.split(",") if s.strip()} or None
    slugs = {s.strip() for s in args.slug.split(",") if s.strip()} or None
    boards = [s.strip() for s in args.boards.split(",") if s.strip()] or None
    include_boards = not args.no_boards

    if args.no_ats:
        providers = set()                          # empty set → no ATS source matches

    results = asyncio.run(run_discovery(
        providers=providers,
        slugs=slugs,
        include_boards=include_boards,
        only_boards=boards,
    ))

    print(summarize(results))
    return 0


if __name__ == "__main__":
    sys.exit(main())
