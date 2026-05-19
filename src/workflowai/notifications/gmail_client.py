"""Gmail API wrapper — read-only access to the user's Gmail for recruiter-response
classification. Never sends mail (Telegram still owns user-facing notifications).

OAuth flow:
  1. User creates a Google Cloud project + enables Gmail API.
  2. Downloads OAuth Desktop credentials JSON to `data/gmail_credentials.json`.
  3. First run of `scripts/setup_gmail_oauth.py` opens browser → user grants
     `gmail.readonly` scope → token saved to `data/gmail_token.json`.
  4. Subsequent runs auto-refresh the token.

Token file is gitignored. Never commits credentials.
"""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import structlog

try:
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build
except ImportError as e:                            # pragma: no cover
    raise RuntimeError(
        "Gmail deps not installed. Run `uv sync --extra gmail`."
    ) from e

from workflowai.config import get_settings

log = structlog.get_logger(__name__)

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]


def _resolve_credentials_path() -> Path:
    return get_settings().db_path.parent / "gmail_credentials.json"


def _resolve_token_path() -> Path:
    return get_settings().db_path.parent / "gmail_token.json"


def _load_or_create_credentials(*, interactive: bool = False) -> Credentials:
    """Returns valid Gmail API credentials. Refreshes expired tokens automatically.

    If no token exists and `interactive=True`, runs the OAuth consent flow
    (opens browser, expects user to authorize). If `interactive=False`, raises.
    """
    creds_path = _resolve_credentials_path()
    token_path = _resolve_token_path()

    creds: Credentials | None = None
    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)

    if creds and creds.valid:
        return creds

    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
        token_path.write_text(creds.to_json(), encoding="utf-8")
        log.info("gmail.token_refreshed")
        return creds

    # No valid creds. Need user consent.
    if not interactive:
        raise RuntimeError(
            f"Gmail OAuth token missing or expired. Run `scripts\\setup_gmail_oauth.py` "
            f"to authorize (one-time). Token file: {token_path}"
        )

    if not creds_path.exists():
        raise RuntimeError(
            f"Gmail OAuth credentials.json missing. Download from Google Cloud Console "
            f"and save to: {creds_path}. See README 'Gmail setup'."
        )

    flow = InstalledAppFlow.from_client_secrets_file(str(creds_path), SCOPES)
    creds = flow.run_local_server(port=0, open_browser=True,
                                    authorization_prompt_message=
                                    "Visit this URL to authorize Gmail readonly access:\n  {url}\n",
                                    success_message="Authorization complete. You can close this browser tab.")
    token_path.write_text(creds.to_json(), encoding="utf-8")
    log.info("gmail.consent_granted", token=str(token_path))
    return creds


# ─── high-level wrapper ──────────────────────────────────────────────────
@dataclass
class GmailMessage:
    """Parsed Gmail message, fields the response classifier needs."""
    id: str                                         # Gmail msg id
    thread_id: str
    from_addr: str
    to_addr: str
    subject: str
    snippet: str
    received_at: str                                # ISO timestamp
    body_text: str
    label_ids: list[str]


def _extract_header(headers: list[dict], name: str) -> str:
    for h in headers:
        if h.get("name", "").lower() == name.lower():
            return h.get("value", "")
    return ""


def _decode_part(part: dict) -> str:
    """Pull text/plain or text/html out of a Gmail message-part. Falls back to
    HTML stripped of tags if no plaintext part exists."""
    body = part.get("body", {})
    data = body.get("data")
    if not data:
        return ""
    raw = base64.urlsafe_b64decode(data).decode("utf-8", errors="replace")
    if part.get("mimeType") == "text/html":
        # Light tag strip — good enough for classification (LLM doesn't care)
        return re.sub(r"<[^>]+>", " ", raw)
    return raw


def _extract_body(payload: dict) -> str:
    """Walk the multipart tree to find a text body."""
    if not payload:
        return ""
    parts = payload.get("parts")
    if not parts:
        # Single-part message
        return _decode_part(payload)

    # Prefer text/plain
    for p in parts:
        if p.get("mimeType") == "text/plain":
            txt = _decode_part(p)
            if txt:
                return txt
    # Fallback: any text/html
    for p in parts:
        if p.get("mimeType") == "text/html":
            txt = _decode_part(p)
            if txt:
                return txt
    # Recurse into nested parts
    for p in parts:
        txt = _extract_body(p)
        if txt:
            return txt
    return ""


class GmailClient:
    """Thin wrapper around googleapiclient's gmail.users.messages API. Stateless
    apart from the cached `service` handle."""

    def __init__(self, creds: Credentials | None = None):
        self._creds = creds or _load_or_create_credentials(interactive=False)
        self._service = build("gmail", "v1", credentials=self._creds,
                                cache_discovery=False)

    def search(self, query: str, *, max_results: int = 50) -> list[str]:
        """Return message ids matching the Gmail search query string.
        See https://support.google.com/mail/answer/7190 for syntax."""
        resp = self._service.users().messages().list(
            userId="me",
            q=query,
            maxResults=max_results,
        ).execute()
        msgs = resp.get("messages", [])
        return [m["id"] for m in msgs]

    def get(self, msg_id: str) -> GmailMessage:
        """Fetch a message by id and parse out the fields we care about."""
        msg = self._service.users().messages().get(
            userId="me", id=msg_id, format="full",
        ).execute()
        payload = msg.get("payload") or {}
        headers = payload.get("headers") or []

        from_addr = _extract_header(headers, "From")
        to_addr = _extract_header(headers, "To")
        subject = _extract_header(headers, "Subject")
        date_header = _extract_header(headers, "Date")
        body = _extract_body(payload)

        return GmailMessage(
            id=msg["id"],
            thread_id=msg.get("threadId", ""),
            from_addr=from_addr,
            to_addr=to_addr,
            subject=subject,
            snippet=msg.get("snippet", ""),
            received_at=date_header,                     # raw RFC822; classifier doesn't need parsed form
            body_text=body,
            label_ids=msg.get("labelIds", []),
        )


def get_gmail_client() -> GmailClient:
    """Lazy singleton — first call triggers token refresh if needed."""
    return GmailClient()
