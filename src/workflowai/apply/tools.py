"""Custom browser-use actions registered via `@tools.action`. These are what
let the Agent talk back to the rest of the system:
  - ask_user_question → Telegram ping + pause
  - save_screenshot   → CDP-based full-page screenshot to disk
  - recall_answer     → check question_bank before bothering the user
  - upload_resume     → file-input setFiles via CDP

The Tools instance is process-shared; the actions read run-context from
`apply_context` (contextvars) so they know which application_id they're in.

NOTE: deliberately NOT using `from __future__ import annotations` here.
browser-use's @tools.action decorator inspects function annotations at runtime
to detect injected special params (like `browser_session: BrowserSession`).
With postponed annotations, those become strings and the type-compat check
fails. Keep annotations as real classes in this file.
"""

import asyncio
import contextvars
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import structlog
from browser_use.browser import BrowserSession
from browser_use.tools.service import Tools

from workflowai.apply.question_bank import recall as qb_recall
from workflowai.config import get_settings
from workflowai.db.dao import ApplicationDAO, connect
from workflowai.notifications.telegram_bot import get_bot
from workflowai.notifications.templates import unknown_question_caption

log = structlog.get_logger(__name__)


@dataclass
class ApplyContext:
    """Per-run context the tools need access to. Set by the runner before
    Agent.run() and read by tools via contextvars."""
    application_id: int
    job_title: str
    company_name: str
    screenshot_dir: Path
    mode: str = "dry_run"


_ctx: contextvars.ContextVar[ApplyContext | None] = contextvars.ContextVar(
    "workflowai_apply_context", default=None,
)


def get_ctx() -> ApplyContext:
    c = _ctx.get()
    if c is None:
        raise RuntimeError("ApplyContext not set — set_apply_context() must be called by runner")
    return c


def set_apply_context(ctx: ApplyContext) -> None:
    _ctx.set(ctx)


# ─── tools instance ────────────────────────────────────────────────────────
tools = Tools()


@tools.action(
    description=(
        "Search the candidate's question bank for a previously-given answer to this "
        "question. ALWAYS call this BEFORE ask_user_question. Returns 'NOT_FOUND' if "
        "no matching answer exists, else the stored answer text."
    ),
)
async def recall_answer(question: str) -> str:
    """Hit the question_bank with a stop-word-normalized signature."""
    settings = get_settings()
    with connect(settings.db_path) as conn:
        lookup = qb_recall(conn, question)
    if not lookup.found:
        return "NOT_FOUND"
    log.info("tools.recall_answer.hit", question_preview=question[:80],
              answer_preview=(lookup.answer or "")[:80], source=lookup.source)
    return lookup.answer or ""


@tools.action(
    description=(
        "Pause the application run, notify the user via Telegram with a screenshot of "
        "the current page, and stop. The user will reply with the answer; on the next "
        "run we'll recall it. Call this when a free-text question has no recall_answer "
        "match and cannot be derived from the candidate profile. Also use for CAPTCHA, "
        "video questions, coding assessments, or any unexpected step."
    ),
)
async def ask_user_question(question: str, browser_session: BrowserSession) -> str:
    """Screenshot, Telegram alert, status transition. Returns a done signal."""
    ctx = get_ctx()
    screenshot_path = await _save_screenshot_internal(browser_session, label="unknown_q")

    # Update DB so reply_watcher knows which app to attach the answer to
    settings = get_settings()
    with connect(settings.db_path) as conn:
        ApplicationDAO.update(conn, ctx.application_id,
                                status="blocked_unknown_question",
                                error=f"Q: {question}",
                                screenshot_dir=str(ctx.screenshot_dir))

    # Ping Telegram
    caption = unknown_question_caption(
        app_id=ctx.application_id,
        role=ctx.job_title,
        company=ctx.company_name,
        question=question,
    )
    try:
        await get_bot().send_photo(screenshot_path, caption=caption)
    except Exception as e:                              # noqa: BLE001
        log.error("tools.ask_user.telegram_send_failed", error=str(e),
                   app_id=ctx.application_id)

    log.info("tools.ask_user_question.sent", app_id=ctx.application_id,
              question_preview=question[:120])
    # Return a string the agent sees as the action result. Agent should stop after this.
    return f"Paused: user notified about question. App#{ctx.application_id} status=blocked_unknown_question."


@tools.action(
    description=(
        "Save a full-page screenshot of the current viewport. Call this at key "
        "milestones (after filling the form, after submission, when something "
        "unexpected appears). `label` becomes part of the filename so screenshots "
        "are easy to identify in the dashboard review queue."
    ),
)
async def save_screenshot(label: str, browser_session: BrowserSession) -> str:
    path = await _save_screenshot_internal(browser_session, label=label)
    log.info("tools.screenshot.saved", path=str(path), label=label)
    return f"Saved screenshot: {path.name}"


@tools.action(
    description=(
        "Upload the candidate's PDF resume to the file input identified by the "
        "given CSS selector. The resume path comes from the candidate profile "
        "(country-specific: India resume vs Australia resume). Returns 'OK' on success "
        "or an error message starting with 'ERROR:'."
    ),
)
async def upload_resume(selector: str, browser_session: BrowserSession) -> str:
    ctx = get_ctx()
    settings = get_settings()

    # Pick the right resume based on the country in the job posting. The runner
    # already set this in the task prompt, but the agent might pass a path here too.
    # For now: derive from profile.yaml.
    from workflowai.config import load_profile
    profile = load_profile()
    links = profile.get("identity", {}).get("links", {})
    # The browser session doesn't know what country; we rely on the agent honoring
    # the profile in the task prompt. Default to India resume for safety.
    resume_path = Path(links.get("resume_pdf_india", "data/resumes/base_resume.pdf"))
    if not resume_path.exists():
        return f"ERROR: resume not found at {resume_path}"

    try:
        # browser-use exposes a controller helper for file uploads; we use it via
        # the session's CDP client. The exact API differs by version — we try the
        # high-level helper first, fall back to raw CDP.
        await browser_session.upload_file_to_element(selector=selector,
                                                       file_path=str(resume_path.resolve()))
        return "OK"
    except AttributeError:
        # Older browser-use: use CDP DOM.setFileInputFiles directly
        try:
            page = await browser_session.get_current_page()  # type: ignore[attr-defined]
            await page.set_input_files(selector, str(resume_path.resolve()))
            return "OK"
        except Exception as e:                                # noqa: BLE001
            return f"ERROR: {e}"
    except Exception as e:                                    # noqa: BLE001
        return f"ERROR: {e}"


# ─── internal helpers ──────────────────────────────────────────────────────
async def _save_screenshot_internal(browser_session: BrowserSession, *, label: str) -> Path:
    """Take a full-page screenshot and save it under data/screenshots/<app_id>/."""
    ctx = get_ctx()
    ctx.screenshot_dir.mkdir(parents=True, exist_ok=True)
    ts = int(time.time())
    target = ctx.screenshot_dir / f"{label}_{ts}.png"

    # browser-use's BrowserSession exposes screenshot helpers; the exact name
    # changes across versions. Try a few.
    bytes_out = None
    for attempt in (
        lambda: browser_session.take_screenshot(full_page=True),
        lambda: browser_session.screenshot(full_page=True),
    ):
        try:
            result = attempt()
            if asyncio.iscoroutine(result):
                bytes_out = await result
            else:
                bytes_out = result
            if bytes_out:
                break
        except (AttributeError, TypeError):
            continue
        except Exception as e:                          # noqa: BLE001
            log.warning("tools.screenshot.attempt_failed", error=str(e))

    if bytes_out is None:
        # Last-resort: write a placeholder so the run can continue
        log.warning("tools.screenshot.no_helper", label=label)
        target.write_bytes(b"")  # empty file; flag in dashboard
        return target

    if isinstance(bytes_out, str):
        # Some versions return base64; decode
        import base64
        try:
            bytes_out = base64.b64decode(bytes_out)
        except Exception:                               # noqa: BLE001
            bytes_out = bytes_out.encode()

    target.write_bytes(bytes_out)
    return target
