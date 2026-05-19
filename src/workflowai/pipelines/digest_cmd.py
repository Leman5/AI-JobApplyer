"""CLI entry: `uv run python -m workflowai.pipelines.digest_cmd`

Sends the daily summary to Telegram and trips any cost-alert thresholds that
crossed since the last run. Scheduled to run at 21:00 IST via Task Scheduler.

Flags:
  --dry-run        Compute stats and print them; do NOT send Telegram message.
  --no-cost-alert  Skip cost-alert check (digest only).
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from workflowai.config import get_settings
from workflowai.db.dao import connect
from workflowai.db.migrations import apply_migrations
from workflowai.logging_setup import setup_logging
from workflowai.notifications.cost_alerts import maybe_alert
from workflowai.notifications.digest_builder import build_digest
from workflowai.notifications.telegram_bot import get_bot
from workflowai.notifications.templates import daily_digest_markdown


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="digest", description=__doc__)
    p.add_argument("--dry-run", action="store_true",
                    help="compute stats but don't send Telegram")
    p.add_argument("--no-cost-alert", action="store_true",
                    help="skip cost-alert tripwire check")
    p.add_argument("--cap-usd", type=float, default=200.0,
                    help="monthly OpenAI cap in USD (default 200)")
    return p.parse_args(argv)


async def _run(args: argparse.Namespace) -> int:
    settings = get_settings()
    apply_migrations(settings.db_path)

    with connect(settings.db_path) as conn:
        stats = build_digest(conn, spend_cap_usd=args.cap_usd)

    msg = daily_digest_markdown(stats.as_dict())
    print(msg)

    if args.dry_run:
        print("\n[--dry-run] not sending Telegram or firing cost alerts.")
        return 0

    # Send the digest first; if Telegram fails we still try cost alerts
    try:
        await get_bot().send_text(msg)
    except Exception as e:                              # noqa: BLE001
        print(f"WARN: failed to send digest: {e}", file=sys.stderr)

    if not args.no_cost_alert:
        with connect(settings.db_path) as conn:
            verdict = await maybe_alert(
                conn,
                current_usd=stats.spend_month_to_date,
                cap_usd=args.cap_usd,
            )
        if verdict.fired:
            print(f"Cost alerts fired: {verdict.fired}")

    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    settings = get_settings()
    setup_logging(level=settings.log_level, logs_dir=settings.logs_dir)
    return asyncio.run(_run(args))


if __name__ == "__main__":
    sys.exit(main())
