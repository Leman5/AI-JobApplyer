"""Poll the user's Gmail inbox for recruiter responses, classify them, store in
the `responses` table, and ping Telegram on positive signals (interview / offer).

Strategy:
  1. Build a Gmail search query restricted to applied-company domains AND the
     last N days.
  2. For each new message id (not yet in `responses.external_id`), fetch full
     message, classify, insert.
  3. If classification ∈ {interview_invite, offer}, fire a high-priority
     Telegram alert immediately.

Defaults are conservative (look back 7 days, max 50 messages per run) so the
first run on a busy inbox doesn't blow up.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Iterable

import structlog
from openai import AsyncOpenAI

from workflowai.config import get_settings
from workflowai.db.dao import ApplicationDAO, ResponseDAO, connect
from workflowai.db.migrations import apply_migrations
from workflowai.notifications.gmail_client import GmailMessage, get_gmail_client
from workflowai.notifications.response_classifier import classify_email
from workflowai.notifications.telegram_bot import get_bot

log = structlog.get_logger(__name__)


@dataclass
class WatcherRunResult:
    messages_scanned: int = 0
    already_recorded: int = 0
    classified: int = 0
    classifications: dict[str, int] = field(default_factory=dict)
    telegram_alerts: int = 0
    errors: list[str] = field(default_factory=list)

    def __str__(self) -> str:
        return (
            f"Response watcher:\n"
            f"  messages scanned:   {self.messages_scanned}\n"
            f"  already recorded:   {self.already_recorded}\n"
            f"  newly classified:   {self.classified}\n"
            f"  breakdown:          {dict(sorted(self.classifications.items()))}\n"
            f"  Telegram alerts:    {self.telegram_alerts}\n"
            f"  errors:             {len(self.errors)}"
        )


def _applied_company_domains(conn) -> set[str]:
    """Collect domain hints from companies we've applied to (live mode). Used to
    narrow the Gmail search query — recruiters typically email from a domain that
    matches or resembles the company name."""
    rows = conn.execute(
        """
        SELECT DISTINCT LOWER(j.company_name) AS company_name
        FROM applications a JOIN jobs j ON a.job_id = j.id
        WHERE a.mode = 'live' AND a.status = 'submitted'
        """,
    ).fetchall()
    return {r["company_name"] for r in rows if r["company_name"]}


def _build_gmail_query(*, days: int = 7) -> str:
    """Generic recent-mail query. Could narrow by domain hints, but recruiters
    often use external email services (Workday emails, etc.), so casting a wider
    net is fine — the classifier weeds out noise."""
    return f"newer_than:{days}d -category:promotions -category:social"


def _find_application_for(message: GmailMessage, conn) -> int | None:
    """Best-effort: try to attach this email to a submitted application by
    matching company name in the From header or subject. Used to fill
    `responses.application_id`. None if no good match."""
    candidates = conn.execute(
        """
        SELECT DISTINCT a.id, LOWER(j.company_name) AS company_name
        FROM applications a JOIN jobs j ON a.job_id = j.id
        WHERE a.mode = 'live' AND a.status = 'submitted'
        ORDER BY a.started_at DESC
        LIMIT 50
        """,
    ).fetchall()
    haystack = f"{message.from_addr}\n{message.subject}".lower()
    for row in candidates:
        name = row["company_name"]
        if name and name in haystack:
            return int(row["id"])
    return None


async def _maybe_alert(*, classification: str, message: GmailMessage,
                        application_id: int | None) -> bool:
    """Fire a Telegram alert for high-signal classifications. Returns True if alert sent."""
    if classification not in ("interview_invite", "offer", "screening_request"):
        return False
    app_tag = f"app#{application_id}" if application_id else "(no matched app)"
    label = {
        "interview_invite": "[Interview invite]",
        "offer": "[OFFER]",
        "screening_request": "[Screening request]",
    }[classification]
    text = (
        f"{label} {app_tag}\n"
        f"From: {message.from_addr}\n"
        f"Subject: {message.subject}\n\n"
        f"{message.snippet[:300]}"
    )
    try:
        await get_bot().send_text(text)
        return True
    except Exception as e:                              # noqa: BLE001
        log.error("response.telegram_alert_failed", error=str(e))
        return False


async def run_response_watcher(*, days: int = 7, max_messages: int = 50) -> WatcherRunResult:
    settings = get_settings()
    apply_migrations(settings.db_path)
    result = WatcherRunResult()

    if not settings.openai_api_key:
        raise RuntimeError("OPENAI_API_KEY missing from .env")

    try:
        gmail = get_gmail_client()
    except RuntimeError as e:
        log.error("response.gmail_unavailable", error=str(e))
        result.errors.append(f"gmail_unavailable: {e}")
        return result

    query = _build_gmail_query(days=days)
    msg_ids = gmail.search(query, max_results=max_messages)
    result.messages_scanned = len(msg_ids)
    log.info("response.scan_start", count=len(msg_ids), query=query)

    if not msg_ids:
        return result

    openai_client = AsyncOpenAI(api_key=settings.openai_api_key)

    try:
        with connect(settings.db_path) as conn:
            for mid in msg_ids:
                # Skip if we've already recorded this message
                existing = conn.execute(
                    "SELECT 1 FROM responses WHERE external_id = ? LIMIT 1",
                    (mid,),
                ).fetchone()
                if existing:
                    result.already_recorded += 1
                    continue

                try:
                    msg = gmail.get(mid)
                except Exception as e:                          # noqa: BLE001
                    log.warning("response.gmail_get_failed", msg_id=mid, error=str(e))
                    result.errors.append(f"gmail_get:{mid}:{e}")
                    continue

                # Classify
                try:
                    cls = await classify_email(
                        openai_client,
                        from_addr=msg.from_addr,
                        subject=msg.subject,
                        body_text=msg.body_text,
                    )
                except Exception as e:                          # noqa: BLE001
                    log.warning("response.classify_failed", msg_id=mid, error=str(e))
                    result.errors.append(f"classify:{mid}:{e}")
                    continue

                # Match to an application (best effort)
                app_id = _find_application_for(msg, conn)

                # Insert into responses
                ResponseDAO.insert(
                    conn,
                    application_id=app_id,
                    source="gmail",
                    external_id=mid,
                    from_addr=msg.from_addr,
                    subject=msg.subject,
                    snippet=msg.snippet,
                    classification=cls.classification,
                    received_at=msg.received_at,
                    full_body=msg.body_text,
                )

                result.classified += 1
                result.classifications[cls.classification] = result.classifications.get(cls.classification, 0) + 1

                # Telegram alert for high-signal classes
                if await _maybe_alert(classification=cls.classification, message=msg, application_id=app_id):
                    result.telegram_alerts += 1

                log.info("response.classified",
                          msg_id=mid, classification=cls.classification,
                          confidence=round(cls.confidence, 2),
                          source=cls.source, app_id=app_id)
    finally:
        await openai_client.close()

    log.info("response.scan_done", **{
        "messages_scanned": result.messages_scanned,
        "classified": result.classified,
        "telegram_alerts": result.telegram_alerts,
    })
    return result
