"""Telegram message templates. All formatted as MarkdownV2 (Telegram's required
escaping) where useful, plain text otherwise. Captions cap at 1024 chars; longer
content goes in a follow-up text message.
"""

from __future__ import annotations

import re

# Telegram MarkdownV2 reserved characters per Bot API docs
_MD2_SPECIALS = r"_*[]()~`>#+-=|{}.!\\"


def md_escape(text: str) -> str:
    """Escape MarkdownV2 special characters. Use on any user-supplied or LLM-generated
    string before splicing it into a MarkdownV2-formatted message."""
    if not text:
        return ""
    pattern = re.compile(f"([{re.escape(_MD2_SPECIALS)}])")
    return pattern.sub(r"\\\1", str(text))


def dry_run_review_caption(*, app_id: int, role: str, company: str,
                            fit_score: int | None, source: str) -> str:
    """Caption attached to the photo album when a dry-run finishes.

    Telegram caption max 1024 chars — keep this lean.
    """
    fit = f"fit={fit_score}/100" if fit_score is not None else "fit=n/a"
    return (
        "[Dry-run review needed]\n"
        f"app#{app_id} | {role} @ {company}\n"
        f"{fit} | source: {source}\n\n"
        "Tap a button below to decide what happens next."
    )


def submitted_caption(*, app_id: int, role: str, company: str) -> str:
    return (
        "[Submitted]\n"
        f"app#{app_id} | {role} @ {company}\n"
        "Confirmation screenshot above."
    )


def unknown_question_caption(*, app_id: int, role: str, company: str, question: str) -> str:
    """When the agent hits a question it can't answer. The form screenshot is
    attached to this caption. User replies in chat with the answer (or /skip).
    Caption max 1024 chars — long questions get truncated."""
    q = question.strip()
    if len(q) > 800:
        q = q[:797] + "..."
    return (
        "[Question I can't answer]\n"
        f"app#{app_id} | {role} @ {company}\n\n"
        f"Q: {q}\n\n"
        "Reply with the answer — I'll remember it for next time. "
        "Or send /skip to abandon this application."
    )


def daily_digest_markdown(stats: dict) -> str:
    """Daily digest sent at 21:00 IST. Plain text — MarkdownV2 would need every
    `.` `(` `)` `-` etc. escaped, including in dollar amounts. Plain text in your
    personal bot looks just fine."""
    return (
        "=== workflowAI daily digest ===\n\n"
        f"Applied today:        {stats.get('applied_today', 0)}\n"
        f"Paused on questions:  {stats.get('paused', 0)}\n"
        f"Pending review:       {stats.get('pending_review', 0)}\n"
        f"Rejected by user:     {stats.get('rejected_by_user', 0)}\n"
        f"Failed:               {stats.get('failed', 0)}\n"
        f"LinkedIn EasyApply skipped: {stats.get('easy_apply_skipped', 0)}\n"
        f"Recruiter responses (24h): {stats.get('responses_24h', 0)}\n\n"
        f"Jobs discovered today: {stats.get('jobs_discovered', 0)}\n"
        f"Jobs scored today:     {stats.get('scored_today', 0)} "
        f"(LLM: {stats.get('llm_scored_today', 0)})\n\n"
        f"OpenAI spend today:        ${stats.get('spend_today', 0):.4f}\n"
        f"OpenAI spend month-to-date: ${stats.get('spend_month_to_date', 0):.4f} "
        f"/ ${stats.get('spend_cap_usd', 200):.0f} cap"
    )


def cost_alert_caption(*, current_usd: float, cap_usd: float, percent: int) -> str:
    return (
        f"[Cost alert]\n"
        f"OpenAI spend has hit ${current_usd:.2f} of ${cap_usd:.2f} monthly cap ({percent}%)."
    )


def linkedin_session_expired_caption() -> str:
    return (
        "[LinkedIn session expired]\n"
        "The Chrome profile is no longer logged in. Run "
        "`scripts\\install_chrome_profile.ps1` and re-login. "
        "LinkedIn discovery is paused for 7 days. "
        "Reply /resume_linkedin to resume earlier."
    )
