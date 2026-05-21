"""CLI entry: `uv run python -m workflowai.pipelines.score_cmd`

Score every job that doesn't yet have a `scores` row. Phase 6 flow:
1. Deterministic filter drops ~70% (no LLM call).
2. gpt-4o-mini first pass on survivors (~$0.0003/job).
3. Borderline scores in [40, 85] escalate to gpt-4o (~$0.005/job) for nuance.
4. Confident skips (<40) and confident applies (>85) trust mini.

Cost expectations (with two-stage):
  ~$0.001 per LLM-scored job average
  ~$0.20-0.30 for 200 jobs/day (down from ~$1.00 with gpt-4o-only)

Flags:
  --limit N       max jobs to consider in this run (default 100)
  --model NAME    override the escalation model (default gpt-4o)
  --concurrency N max concurrent LLM calls (default 2 — safe for tier-1 TPM)
  --no-two-stage  legacy mode: gpt-4o for everything (for cost comparison only)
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
    p.add_argument("--model", default=DEFAULT_MODEL,
                    help="escalation model when two-stage is enabled (default gpt-4o)")
    p.add_argument("--concurrency", type=int, default=2,
                    help="max concurrent LLM calls (default 2 — safe for OpenAI tier-1 TPM=30k; raise to 4-8 on higher tiers)")
    p.add_argument("--no-two-stage", action="store_true",
                    help="disable Phase 6 two-stage scoring; use --model for every survivor")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    settings = get_settings()
    setup_logging(level=settings.log_level, logs_dir=settings.logs_dir)

    summary = asyncio.run(score_unscored_jobs(
        limit=args.limit,
        model=args.model,
        concurrency=args.concurrency,
        use_two_stage=not args.no_two_stage,
    ))
    print(summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
