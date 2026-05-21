"""apply_to_job(application_id, mode) — orchestrate one application end-to-end.

Sequence:
  1. Load job + profile + context.
  2. Build browser session + LLM (throttled).
  3. Build Agent with our custom tools and the natural-language task.
  4. Run Agent.run(max_steps=N). Each agent step is one throttled OpenAI call.
  5. After Agent.run completes:
       - dry_run mode: send Telegram review with screenshot album + buttons.
       - live mode: send Telegram "submitted" confirmation.
  6. Persist agent history + screenshots dir + final status.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path
from typing import Any, Literal

import structlog
from browser_use import Agent

from workflowai.apply.browser_factory import build_browser_session
from workflowai.apply.llm import ThrottledChatOpenAI, UsageAccumulator
from workflowai.apply.task_template import build_task
from workflowai.apply.tools import ApplyContext, set_apply_context, tools
from workflowai.config import get_settings, load_profile
from workflowai.db.dao import ApplicationDAO, JobDAO, connect
from workflowai.db.migrations import apply_migrations
from workflowai.notifications.inline_keyboards import dry_run_review_keyboard
from workflowai.notifications.telegram_bot import get_bot
from workflowai.notifications.templates import (
    dry_run_review_caption,
    submitted_caption,
)

log = structlog.get_logger(__name__)


async def apply_to_job(
    application_id: int,
    *,
    mode: Literal["dry_run", "live"] | None = None,
    max_steps: int | None = None,
    headless: bool = False,
) -> dict[str, Any]:
    """Run one application. Returns a result dict with `status`, `screenshots`,
    `agent_steps`, and `final_status`."""
    settings = get_settings()
    apply_migrations(settings.db_path)
    profile = load_profile()

    if mode is None:
        mode = "dry_run" if settings.mode == "dry_run" else "live"
    if max_steps is None:
        max_steps = settings.max_steps_per_application

    if not settings.openai_api_key:
        raise RuntimeError("OPENAI_API_KEY missing from .env")

    # ─── load app + job ────────────────────────────────────────────────
    with connect(settings.db_path) as conn:
        app = ApplicationDAO.get(conn, application_id)
        if app is None:
            raise ValueError(f"application_id {application_id} not found")
        job = JobDAO.get(conn, app["job_id"])
        if job is None:
            raise ValueError(f"job_id {app['job_id']} (referenced by app#{application_id}) not found")
        # Guard against re-submitting an already-live job
        if mode == "live" and ApplicationDAO.has_live_application(conn, job["id"]) and app["status"] != "approved_after_review":
            raise RuntimeError(f"job {job['id']} already has a live application; refusing to duplicate")

        ApplicationDAO.update(conn, application_id, status="running")
        job_dict = {k: job[k] for k in job.keys()}

    # ─── set up context for tools ──────────────────────────────────────
    screenshot_dir = settings.screenshots_dir / str(application_id)
    screenshot_dir.mkdir(parents=True, exist_ok=True)
    ctx = ApplyContext(
        application_id=application_id,
        job_title=job_dict.get("title", "(unknown)"),
        company_name=job_dict.get("company_name", "(unknown)"),
        screenshot_dir=screenshot_dir,
        mode=mode,
    )
    set_apply_context(ctx)

    # ─── browser + LLM ─────────────────────────────────────────────────
    browser_session = build_browser_session(headless=headless)
    # Phase 6: per-application token accumulator so we can write exact cost to
    # applications.llm_cost_usd at the end of the run.
    usage = UsageAccumulator()
    llm = ThrottledChatOpenAI(
        model="gpt-4o",
        api_key=settings.openai_api_key,
        temperature=0.0,
        accumulator=usage,
    )

    task = build_task(job=job_dict, profile=profile, mode=mode, application_id=application_id)

    # browser-use's built-in `upload_file` action only accepts paths declared
    # up-front via `available_file_paths`. Without this, every resume upload
    # attempt fails with "File path ... is not available". Expose BOTH country
    # resumes so the agent picks the right one based on the task prompt's guidance.
    resumes_to_expose: list[str] = []
    links = profile.get("identity", {}).get("links", {}) or {}
    for key in ("resume_pdf_india", "resume_pdf_australia"):
        path = links.get(key)
        if path:
            resolved = Path(path).resolve()
            if resolved.exists():
                resumes_to_expose.append(str(resolved))
            else:
                log.warning("apply.resume_missing", key=key, path=str(resolved))

    log.info("apply.start", app_id=application_id, mode=mode, max_steps=max_steps,
              company=ctx.company_name, role=ctx.job_title, url=job_dict.get("apply_url"),
              available_files=resumes_to_expose)

    agent = Agent(
        task=task,
        llm=llm,
        browser_session=browser_session,
        tools=tools,
        available_file_paths=resumes_to_expose,
        max_failures=3,
        step_timeout=180,
        use_vision=True,
        # Phase 6: disable browser-use's per-step judge pass. It runs an extra
        # LLM evaluation each step grading the agent's own work — useful in
        # research/eval, wasteful in production. ~50% LLM-call reduction per step.
        use_judge=False,
    )

    history = None
    error: str | None = None
    agent_success = True                                 # default to True; gets flipped below if agent reports failure
    try:
        history = await agent.run(max_steps=max_steps)
        # Detect agent self-reported failure (judge verdict or done(success=False)).
        # `history` is an AgentHistoryList with a .is_successful() method in modern browser-use.
        try:
            if hasattr(history, "is_successful"):
                agent_success = bool(history.is_successful())
            elif hasattr(history, "is_done") and hasattr(history, "successful"):
                agent_success = bool(history.successful)
        except Exception:                               # noqa: BLE001
            pass
    except Exception as e:                              # noqa: BLE001
        error = str(e)
        agent_success = False
        log.error("apply.agent_failed", app_id=application_id, error=error)
    finally:
        # Always take a final screenshot of whatever's on screen — agents don't
        # reliably call our save_screenshot tool. Do this BEFORE closing the browser
        # so we have something to show the user even on agent failure.
        try:
            await _force_final_screenshot(browser_session, screenshot_dir)
        except Exception as e:                          # noqa: BLE001
            log.warning("apply.final_screenshot_failed", error=str(e))

        # browser-use 0.11+ uses stop()/kill() on BrowserSession (no .close()).
        # Try gentle shutdown first, fall back to force-kill.
        for attempt_name in ("stop", "kill"):
            method = getattr(browser_session, attempt_name, None)
            if method is None:
                continue
            try:
                result = method()
                if asyncio.iscoroutine(result):
                    await result
                break
            except Exception as e:                      # noqa: BLE001
                log.warning("apply.browser_close_attempt_failed",
                             method=attempt_name, error=str(e))

    # ─── persist + transition status ──────────────────────────────────
    history_dump = _safe_dump_history(history)
    screenshots = sorted(screenshot_dir.glob("*.png"))

    with connect(settings.db_path) as conn:
        # If a custom tool already transitioned the status (e.g. ask_user_question →
        # blocked_unknown_question), don't overwrite it. Re-read first.
        current = ApplicationDAO.get(conn, application_id)
        current_status = current["status"] if current else "running"

        if current_status == "blocked_unknown_question":
            final_status = "blocked_unknown_question"
        elif error or not agent_success:
            # Agent self-reported failure OR raised an exception
            final_status = "failed"
            if not error:
                error = "agent reported failure (see agent_steps_json)"
        elif mode == "dry_run":
            final_status = "filled_pending_review"
        else:
            final_status = "submitted"

        ApplicationDAO.update(
            conn, application_id,
            status=final_status,
            agent_steps_json=history_dump,
            screenshot_dir=str(screenshot_dir),
            error=error,
            finished_at=_now_iso(),
            # Phase 6: exact per-application OpenAI cost (was always-NULL before).
            llm_cost_usd=round(usage.usd_cost, 6),
        )

    log.info("apply.llm_usage",
              app_id=application_id, calls=usage.calls,
              prompt_tokens=usage.prompt_tokens,
              cached_input_tokens=usage.cached_input_tokens,
              completion_tokens=usage.completion_tokens,
              usd_cost=round(usage.usd_cost, 4))

    # ─── notify Telegram ───────────────────────────────────────────────
    try:
        await _send_telegram_outcome(
            app_id=application_id,
            mode=mode,
            final_status=final_status,
            screenshots=screenshots,
            job=job_dict,
        )
    except Exception as e:                              # noqa: BLE001
        log.error("apply.telegram_outcome_failed", error=str(e))

    log.info("apply.done", app_id=application_id, final_status=final_status,
              screenshot_count=len(screenshots))

    return {
        "application_id": application_id,
        "final_status": final_status,
        "screenshots": [str(p) for p in screenshots],
        "error": error,
        "agent_step_count": _step_count(history),
    }


# ─── helpers ──────────────────────────────────────────────────────────────
def _now_iso() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


async def _force_final_screenshot(browser_session: Any, screenshot_dir: Path) -> None:
    """Take a snapshot of whatever's on screen, regardless of whether the agent
    called our `save_screenshot` tool. This is the fallback that ensures the
    Telegram review always has SOMETHING to show, even on agent failure.

    Tries multiple browser-use API shapes (the screenshot method moved between
    versions): take_screenshot(full_page=True), screenshot(), and the CDP raw
    Page.captureScreenshot.
    """
    import base64
    import time
    target = screenshot_dir / f"final_{int(time.time())}.png"
    screenshot_dir.mkdir(parents=True, exist_ok=True)

    raw: Any = None
    # browser-use exposes several variants across versions; try each.
    for attempt in (
        lambda: getattr(browser_session, "take_screenshot", lambda **_k: None)(full_page=True),
        lambda: getattr(browser_session, "screenshot", lambda **_k: None)(),
        lambda: getattr(browser_session, "take_screenshot", lambda: None)(),
    ):
        try:
            r = attempt()
            if asyncio.iscoroutine(r):
                r = await r
            if r:
                raw = r
                break
        except (AttributeError, TypeError):
            continue
        except Exception as e:                          # noqa: BLE001
            log.debug("apply.screenshot_variant_failed", error=str(e))
            continue

    if raw is None:
        # Last resort: try CDP directly
        try:
            cdp = getattr(browser_session, "cdp_client", None)
            if cdp is not None:
                result = await cdp.send("Page.captureScreenshot",
                                         {"format": "png", "captureBeyondViewport": True})
                if isinstance(result, dict):
                    raw = result.get("data")
        except Exception as e:                          # noqa: BLE001
            log.debug("apply.cdp_screenshot_failed", error=str(e))

    if not raw:
        log.warning("apply.no_screenshot_method_worked")
        return

    if isinstance(raw, str):
        try:
            raw = base64.b64decode(raw)
        except Exception:                               # noqa: BLE001
            raw = raw.encode()

    target.write_bytes(raw)
    log.info("apply.final_screenshot_saved", path=str(target), bytes=len(raw))


def _safe_dump_history(history: Any) -> str:
    """Serialize the AgentHistoryList to JSON (best-effort)."""
    if history is None:
        return "[]"
    try:
        if hasattr(history, "model_dump"):
            return json.dumps(history.model_dump(), default=str)
        if hasattr(history, "model_dump_json"):
            return history.model_dump_json()
        return json.dumps(str(history))
    except Exception:                                   # noqa: BLE001
        return json.dumps({"error": "history serialization failed"})


def _step_count(history: Any) -> int:
    if history is None:
        return 0
    try:
        if hasattr(history, "history"):
            return len(history.history)
        if hasattr(history, "__len__"):
            return len(history)
    except Exception:                                   # noqa: BLE001
        pass
    return 0


async def _send_telegram_outcome(*, app_id: int, mode: str, final_status: str,
                                   screenshots: list[Path], job: dict[str, Any]) -> None:
    bot = get_bot()
    company = job.get("company_name", "(unknown)")
    role = job.get("title", "(unknown)")
    source = job.get("source", "?")

    if final_status == "blocked_unknown_question":
        # The ask_user_question tool already pinged Telegram with the question +
        # screenshot, so we don't double-message.
        return

    if final_status == "failed":
        await bot.send_text(f"[Apply failed]\napp#{app_id} | {role} @ {company}\nCheck logs.")
        return

    if not screenshots:
        await bot.send_text(
            f"app#{app_id} reached final_status={final_status} but no screenshots were saved."
        )
        return

    if mode == "dry_run" and final_status == "filled_pending_review":
        # Try to fetch the most recent score to surface fit_score in the caption
        from workflowai.config import get_settings as _gs
        with connect(_gs().db_path) as conn:
            row = conn.execute(
                "SELECT fit_score FROM scores WHERE job_id = ? AND model LIKE 'gpt-%' "
                "ORDER BY scored_at DESC LIMIT 1",
                (job.get("id"),),
            ).fetchone()
        fit_score = row["fit_score"] if row else None

        caption = dry_run_review_caption(
            app_id=app_id, role=role, company=company,
            fit_score=fit_score, source=source,
        )
        keyboard = dry_run_review_keyboard(app_id)

        # If multiple screenshots, send the most relevant ones as an album + caption.
        # We pick last ~6 to stay under Telegram's 10-photo album cap.
        album_paths = screenshots[-6:]
        if len(album_paths) > 1:
            await bot.send_album(album_paths, caption=caption)
            # Inline keyboards aren't supported on media-group; send a follow-up message
            await bot.send_text(
                f"app#{app_id} — tap a button:", keyboard=keyboard,
            )
        else:
            await bot.send_photo(album_paths[0], caption=caption, keyboard=keyboard)
        return

    if mode == "live" and final_status == "submitted":
        caption = submitted_caption(app_id=app_id, role=role, company=company)
        # Take the most recent screenshot as confirmation
        await bot.send_photo(screenshots[-1], caption=caption)
        return

    # Fallback
    await bot.send_text(
        f"app#{app_id} final_status={final_status} mode={mode} (no specific outcome handler)"
    )


def main_cli_entry(application_id: int, *, mode: str | None = None) -> None:
    """`uv run python -m workflowai.apply.runner --app-id N`"""
    asyncio.run(apply_to_job(application_id, mode=mode))                  # type: ignore[arg-type]
