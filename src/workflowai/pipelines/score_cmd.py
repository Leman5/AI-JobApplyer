"""CLI entry: `uv run python -m workflowai.pipelines.score_cmd`

Score every job that doesn't yet have a `scores` row. Two-stage funnel:
1. Deterministic filter drops ~70% (no LLM call).
2. gpt-4o via OpenAI Structured Outputs scores the rest.

Cost expectations:
  ~$0.005 per LLM-scored job after cache warmup
  ~$1 for 200 jobs/day

Flags:
  --limit N       max jobs to consider in this run (default 100)
  --model NAME    override model (default gpt-4o)
  --concurrency N max concurrent LLM calls (default 4)
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from workflowai.config import get_settings
from workflowai.logging_setup import setup_logging
from workflowai.scoring.scorer import DEFAULT_MODEL, score_unscored_jobs


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="score", description=__doc__)
    p.add_argument("--limit", type=int, default=100, help="max jobs to score this run")
    p.add_argument("--model", default=DEFAULT_MODEL, help="OpenAI model name")
    p.add_argument("--concurrency", type=int, default=2,
                    help="max concurrent LLM calls (default 2 — safe for OpenAI tier-1 TPM=30k; raise to 4-8 on higher tiers)")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    settings = get_settings()
    setup_logging(level=settings.log_level, logs_dir=settings.logs_dir)

    summary = asyncio.run(score_unscored_jobs(
        limit=args.limit,
        model=args.model,
        concurrency=args.concurrency,
    ))
    print(summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
