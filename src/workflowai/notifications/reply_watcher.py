"""Long-polls Telegram getUpdates for user replies + inline-button callbacks.

Routes events:
- Inline button taps (CallbackQuery) → ApplicationDAO status transitions.
- Text replies → if a question is pending for this user, store in question_bank.
- Slash commands → /skip, /pause, /resume_linkedin, /status.

Run via `uv run python -m workflowai.notifications.reply_watcher` as a long-lived
background process, OR call run_once() from the apply runner to poll on-demand
after sending an unknown-question prompt.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from dataclasses import dataclass
from typing import Any

import structlog
from telegram import CallbackQuery, Update
from telegram.error import TelegramError

from workflowai.config import get_settings
from workflowai.db.dao import ApplicationDAO, connect
from workflowai.notifications.inline_keyboards import (
    ACTION_APPROVE,
    ACTION_EDIT_RETRY,
    ACTION_REJECT,
    decode_callback_data,
)
from workflowai.notifications.telegram_bot import get_bot

log = structlog.get_logger(__name__)


@dataclass
class WatcherState:
    """Tracks the last update_id we processed so getUpdates only returns new
    events. Persisted to SQLite via a single-row table-less SELECT — for v1 we
    keep it in memory and accept that a process restart re-processes the last
    batch (idempotent operations make this safe)."""
    last_update_id: int = 0


def _get_pending_question_app(conn: sqlite3.Connection) -> sqlite3.Row | None:
    """Find the most-recent app waiting on a user reply."""
    return conn.execute(
        """
        SELECT a.*, j.title, j.company_name
        FROM applications a
        JOIN jobs j ON j.id = a.job_id
        WHERE a.status = 'blocked_unknown_question'
        ORDER BY a.started_at DESC
        LIMIT 1
        """,
    ).fetchone()


async def _safe_answer(cq: CallbackQuery, text: str = "", *,
                         show_alert: bool = False) -> None:
    """Acknowledge the tap toast. Swallow expired-query errors — Telegram
    requires this within 15s of the tap, but the rest of the handler runs
    regardless. We never want a stale ack to block a real status transition."""
    try:
        await cq.answer(text, show_alert=show_alert)
    except TelegramError as e:
        log.debug("reply.answer_callback_skipped", error=str(e))


async def _safe_clear_keyboard(cq: CallbackQuery) -> None:
    """Strip the inline keyboard from the original message after a decision so
    the user can't double-tap. Swallow errors (message too old to edit, etc)."""
    try:
        await cq.edit_message_reply_markup(reply_markup=None)
    except TelegramError as e:
        log.debug("reply.edit_keyboard_skipped", error=str(e))


async def handle_callback_query(cq: CallbackQuery, conn: sqlite3.Connection) -> None:
    """User tapped an inline button on a dry-run review message."""
    try:
        action, app_id = decode_callback_data(cq.data or "")
    except ValueError as e:
        log.warning("reply.bad_callback_data", error=str(e), data=cq.data)
        await _safe_answer(cq, "Invalid button data")
        return

    app = ApplicationDAO.get(conn, app_id)
    if app is None:
        # Always emit a chat message so the user sees feedback, even if cq.answer expired
        await _safe_answer(cq, f"App #{app_id} not found", show_alert=True)
        try:
            await get_bot().send_text(
                f"Button tapped for app#{app_id}, but no such application exists. "
                f"(That was probably the Phase 4 wiring test — there was no real app behind it.)"
            )
        except Exception as e:                          # noqa: BLE001
            log.error("reply.send_text_failed", error=str(e))
        return

    if action == ACTION_APPROVE:
        ApplicationDAO.update(conn, app_id, status="approved_after_review")
        log.info("reply.approved", app_id=app_id)
        await _safe_answer(cq, "Approved — will submit live on next run")
        await _safe_clear_keyboard(cq)
        await get_bot().send_text(f"app#{app_id} approved. Re-queued for live submission.")
    elif action == ACTION_REJECT:
        ApplicationDAO.update(conn, app_id, status="rejected_by_user")
        log.info("reply.rejected", app_id=app_id)
        await _safe_answer(cq, "Rejected")
        await _safe_clear_keyboard(cq)
        await get_bot().send_text(f"app#{app_id} rejected.")
    elif action == ACTION_EDIT_RETRY:
        await _safe_answer(cq, "Edit & Retry coming in Phase 5", show_alert=True)
    else:
        await _safe_answer(cq, f"Unknown action: {action}", show_alert=True)


async def handle_text_message(text: str, conn: sqlite3.Connection) -> None:
    """Process a freeform user reply. If a question is pending, store it in
    the question bank; otherwise log+ignore."""
    text = text.strip()
    if not text:
        return

    # Slash commands
    if text.startswith("/"):
        await _handle_command(text, conn)
        return

    app = _get_pending_question_app(conn)
    if app is None:
        # No context — likely user sent a stray message. Acknowledge.
        await get_bot().send_text(
            "No application is currently waiting for an answer. "
            "Send /status to see what's queued."
        )
        return

    # Retrieve the pending question text from the application's error field
    err = app["error"] or ""
    question_text = err.replace("Q: ", "", 1) if err.startswith("Q: ") else err

    # Save the answer
    from workflowai.apply.question_bank import remember
    remember(conn, question_text=question_text or "unknown", answer=text,
             source="user_telegram_reply", confidence=1.0)

    # Unblock the app — re-queue it
    ApplicationDAO.update(conn, app["id"], status="queued",
                            error=None)

    log.info("reply.answer_captured", app_id=app["id"],
              question_preview=(question_text or "")[:80],
              answer_preview=text[:80])

    await get_bot().send_text(
        f"Got it. Saved your answer for app#{app['id']}. "
        f"This application is re-queued and the answer will be reused on similar questions."
    )


async def _handle_command(text: str, conn: sqlite3.Connection) -> None:
    """Slash commands."""
    cmd = text.split()[0].lower()

    if cmd == "/skip":
        app = _get_pending_question_app(conn)
        if app is None:
            await get_bot().send_text("Nothing pending to skip.")
            return
        ApplicationDAO.update(conn, app["id"], status="rejected_by_user",
                                error="user /skip")
        await get_bot().send_text(f"Skipped app#{app['id']}.")

    elif cmd == "/status":
        with conn:
            pending = len(ApplicationDAO.pending_review(conn))
            today = ApplicationDAO.count_today(conn)
        await get_bot().send_text(
            f"Today: {today} apps started. {pending} pending review."
        )

    elif cmd == "/pause":
        # TODO Phase 5: persist a "paused" flag to disable apply pipeline
        await get_bot().send_text("Pause/resume not yet implemented (Phase 5).")

    elif cmd == "/resume_linkedin":
        # TODO Phase 5: clear linkedin_rate_limit.paused_until
        await get_bot().send_text("LinkedIn discovery resume not yet implemented (Phase 5).")

    else:
        await get_bot().send_text(f"Unknown command: {cmd}")


async def process_updates(updates: list[Update], conn: sqlite3.Connection) -> None:
    for u in updates:
        try:
            if u.callback_query is not None:
                await handle_callback_query(u.callback_query, conn)
            elif u.message is not None and u.message.text:
                await handle_text_message(u.message.text, conn)
        except Exception as e:                          # noqa: BLE001
            log.error("reply.update_failed", error=str(e), update_id=u.update_id)


async def watch_forever(*, poll_interval_seconds: float = 5.0) -> None:
    """Long-poll loop. Run as a separate process or background task.
    Uses Telegram's long-polling (timeout=25s) so it's gentle on the network."""
    settings = get_settings()
    bot = get_bot()._get_bot()
    state = WatcherState()
    log.info("reply_watcher.start", poll_interval=poll_interval_seconds)

    while True:
        try:
            updates = await bot.get_updates(
                offset=state.last_update_id + 1 if state.last_update_id else None,
                timeout=25,
                allowed_updates=["message", "callback_query"],
            )
            if updates:
                state.last_update_id = max(u.update_id for u in updates)
                with connect(settings.db_path) as conn:
                    await process_updates(updates, conn)
        except TelegramError as e:
            log.warning("reply_watcher.telegram_error", error=str(e))
            await asyncio.sleep(poll_interval_seconds)
        except asyncio.CancelledError:
            log.info("reply_watcher.cancelled")
            raise
        except Exception as e:                          # noqa: BLE001
            log.error("reply_watcher.unexpected", error=str(e))
            await asyncio.sleep(poll_interval_seconds)


async def run_once(*, timeout_seconds: int = 25) -> int:
    """Poll once for any pending updates, process them, return count. Useful from
    the apply runner immediately after sending an unknown_question prompt."""
    settings = get_settings()
    bot = get_bot()._get_bot()
    updates = await bot.get_updates(timeout=timeout_seconds,
                                     allowed_updates=["message", "callback_query"])
    with connect(settings.db_path) as conn:
        await process_updates(updates, conn)
    return len(updates)


def main() -> None:
    """`uv run python -m workflowai.notifications.reply_watcher`"""
    import sys
    from workflowai.logging_setup import setup_logging
    settings = get_settings()
    setup_logging(level=settings.log_level, logs_dir=settings.logs_dir)
    try:
        asyncio.run(watch_forever())
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()
