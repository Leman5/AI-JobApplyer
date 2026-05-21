"""CLI entry: `uv run python -m workflowai.pipelines.apply_cmd [options]`

Picks N highest-scoring 'apply'-decision jobs that don't yet have a live
application and runs the form-filler against each in sequence.

Flags:
  --app-id N      Run a specific application (re-run / debug)
  --job-id N      Create a new application for this specific job and run
  --mode MODE     'dry_run' (default — set via .env WORKFLOWAI_MODE) or 'live'
  --limit N       Max applications per run (default: settings.max_apps_per_day)
  --headless      Headless Chrome (NOT recommended for v1; LinkedIn detects)
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from typing import Any

import structlog

from workflowai.apply.runner import apply_to_job
from workflowai.config import get_settings
from workflowai.db.dao import ApplicationDAO, connect
from workflowai.db.migrations import apply_migrations
from workflowai.logging_setup import setup_logging

log = structlog.get_logger(__name__)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="apply", description=__doc__)
    p.add_argument("--app-id", type=int, help="run a specific application")
    p.add_argument("--job-id", type=int, help="create a new application for this job and run")
    p.add_argument("--mode", choices=["dry_run", "live"], default=None,
                    help="override mode (default: WORKFLOWAI_MODE env)")
    p.add_argument("--limit", type=int, help="max applications this run")
    p.add_argument("--headless", action="store_true",
                    help="headless Chrome (not recommended — LinkedIn detects)")
    return p.parse_args(argv)


def _select_candidates(limit: int) -> list[dict[str, Any]]:
    """Pick the top N jobs whose latest score = 'apply' and which don't yet have a
    queued/running/submitted application. Returns a list of {job_id, fit_score} rows."""
    settings = get_settings()
    apply_migrations(settings.db_path)
    with connect(settings.db_path) as conn:
        # Per-job latest LLM score
        rows = conn.execute(
            """
            WITH latest AS (
                SELECT job_id, fit_score, decision,
                       row_number() OVER (PARTITION BY job_id ORDER BY scored_at DESC) AS rn
                FROM scores
                WHERE model LIKE 'gpt-%' AND model NOT LIKE '%error%'
            )
            SELECT j.id AS job_id, j.title, j.company_name, latest.fit_score
            FROM jobs j
            JOIN latest ON latest.job_id = j.id AND latest.rn = 1 AND latest.decision = 'apply'
            WHERE NOT EXISTS (
                SELECT 1 FROM applications a
                WHERE a.job_id = j.id
                  AND a.status IN ('queued', 'running', 'filled_pending_review',
                                    'approved_after_review', 'submitted')
            )
            ORDER BY latest.fit_score DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [{"job_id": r["job_id"], "title": r["title"],
                  "company_name": r["company_name"], "fit_score": r["fit_score"]} for r in rows]


def _month_to_date_spend(conn) -> float:
    """Sum gpt-* token cost for the current calendar month."""
    sql = (
        "SELECT COALESCE(SUM("
        "  (prompt_tokens - COALESCE(cached_input_tokens, 0)) * 2.50e-6"
        " + COALESCE(cached_input_tokens, 0) * 1.25e-6"
        " + COALESCE(completion_tokens, 0) * 10.00e-6"
        "), 0) FROM scores "
        "WHERE strftime('%Y-%m', scored_at) = strftime('%Y-%m', 'now') "
        "AND model LIKE 'gpt-%' AND model NOT LIKE '%error%'"
    )
    return float(conn.execute(sql).fetchone()[0])


def _is_spend_capped(conn, cap_usd: float = 200.0, fraction: float = 0.95) -> tuple[bool, float]:
    """Return (capped?, current_spend_usd). 'Capped' = at or above `fraction` of cap."""
    spend = _month_to_date_spend(conn)
    return spend >= cap_usd * fraction, spend


def _pick_approved_for_live_rerun(conn) -> list[dict[str, Any]]:
    """Phase 6: pick applications the user has approved via Telegram but which
    haven't yet been re-run in live mode.

    The watcher transitions status: filled_pending_review -> approved_after_review
    when the user taps "Approve & Submit Live". The runner accepts re-running an
    existing application in live mode if status == 'approved_after_review' (per
    the has_live_application guard). This is the missing pickup step.

    We re-use the same application_id (no new row) so the user's approval flows
    directly to a single live submission attempt.
    """
    rows = conn.execute(
        """
        SELECT a.id AS application_id,
               j.id AS job_id, j.title, j.company_name
        FROM applications a
        JOIN jobs j ON j.id = a.job_id
        WHERE a.status = 'approved_after_review'
        ORDER BY a.started_at ASC
        """,
    ).fetchall()
    return [{"application_id": r["application_id"], "job_id": r["job_id"],
              "title": r["title"], "company_name": r["company_name"]} for r in rows]


async def _run(args: argparse.Namespace) -> int:
    settings = get_settings()
    apply_migrations(settings.db_path)

    # Spend guardrail: if we're at >=95% of the monthly OpenAI cap, refuse to run
    # apply (each application costs ~$0.30-0.50). Cost-alert tripwire still fires
    # via digest_cmd to nudge the user.
    with connect(settings.db_path) as conn:
        capped, spend = _is_spend_capped(conn)
    if capped:
        msg = (f"apply_cmd skipped: month-to-date OpenAI spend is ${spend:.2f} "
               f"(>=95% of $200 cap). Increase cap in apply_cmd.py or wait for the "
               f"month to roll over.")
        print(msg)
        log.warning("apply.spend_cap_reached", spend=spend)
        try:
            from workflowai.notifications.telegram_bot import get_bot
            await get_bot().send_text(f"[Auto-paused] {msg}")
        except Exception as e:                          # noqa: BLE001
            log.error("apply.spend_cap_notify_failed", error=str(e))
        return 0

    if args.app_id:
        # Specific application — re-run / debug
        result = await apply_to_job(args.app_id, mode=args.mode, headless=args.headless)
        print(result)
        return 0

    if args.job_id:
        # Create a fresh application for the given job
        mode = args.mode or settings.mode
        with connect(settings.db_path) as conn:
            app_id = ApplicationDAO.create(conn, job_id=args.job_id, mode=mode)
        log.info("apply.created_application", app_id=app_id, job_id=args.job_id, mode=mode)
        result = await apply_to_job(app_id, mode=mode, headless=args.headless)
        print(result)
        return 0

    # Default flow has TWO batches in sequence:
    #   1) `approved_after_review` apps  (live re-run of user-approved dry-runs)
    #   2) Fresh top-N apply-decision jobs (dry-run or live per mode)
    limit = args.limit or settings.max_apps_per_day
    mode = args.mode or settings.mode

    # ─── Batch 1: live re-run any apps the user already approved via Telegram ──
    with connect(settings.db_path) as conn:
        approved = _pick_approved_for_live_rerun(conn)
    if approved:
        log.info("apply.approved_rerun_batch", count=len(approved))
        print(f"\n=== Batch 1: live re-running {len(approved)} approved app(s) ===")
        for a in approved:
            try:
                out = await apply_to_job(
                    a["application_id"], mode="live", headless=args.headless,
                )
                print(f"app#{a['application_id']} | {a['title']} @ {a['company_name']} | {out['final_status']}")
            except Exception as e:                      # noqa: BLE001
                log.error("apply.approved_rerun_failed",
                           app_id=a["application_id"], error=str(e))
                print(f"app#{a['application_id']} FAILED: {e}")
                # Don't let a single approval-rerun failure block the rest of the batch.

    # Trim the new-candidate cap by how many approved-reruns we already ran,
    # so we never exceed max_apps_per_day across both batches combined.
    remaining_budget = max(0, limit - len(approved))
    if remaining_budget == 0:
        print(f"\nDaily budget exhausted by approved-rerun batch ({limit}/{limit}). Stopping.")
        return 0

    # ─── Batch 2: fresh apply-decision candidates ────────────────────────────
    candidates = _select_candidates(remaining_budget)
    if not candidates:
        if approved:
            print("\nNo new apply-decision candidates left to process.")
        else:
            print("No apply-decision candidates without an existing application. "
                   "Run scoring first or curate companies.yaml.")
        return 0

    log.info("apply.batch_start", count=len(candidates), mode=mode)
    print(f"\n=== Batch 2: {mode}-running {len(candidates)} new candidate(s) ===")

    results = []
    with connect(settings.db_path) as conn:
        for c in candidates:
            app_id = ApplicationDAO.create(conn, job_id=c["job_id"], mode=mode)
            results.append((app_id, c))

    # Run each in sequence (the global OpenAI throttle would force serialization anyway)
    for app_id, c in results:
        try:
            out = await apply_to_job(app_id, mode=mode, headless=args.headless)
            print(f"app#{app_id} | {c['title']} @ {c['company_name']} | {out['final_status']}")
        except Exception as e:                          # noqa: BLE001
            log.error("apply.batch_item_failed", app_id=app_id, error=str(e))
            print(f"app#{app_id} FAILED: {e}")

    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    settings = get_settings()
    setup_logging(level=settings.log_level, logs_dir=settings.logs_dir)
    return asyncio.run(_run(args))


if __name__ == "__main__":
    sys.exit(main())
