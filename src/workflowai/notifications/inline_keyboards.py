"""Inline keyboards for Telegram messages.

Callback data is encoded as `action:app_id` so reply_watcher can decode and route.
Keep callback_data under 64 bytes — Telegram's hard limit.
"""

from __future__ import annotations

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

# Action prefixes — keep short to fit callback_data under 64 bytes
ACTION_APPROVE = "appr"          # approve dry-run → submit live
ACTION_REJECT = "rej"            # reject → mark as rejected_by_user
ACTION_EDIT_RETRY = "edit"       # retry with user-supplied tweak (Phase 5)


def _cb(action: str, app_id: int) -> str:
    return f"{action}:{app_id}"


def decode_callback_data(data: str) -> tuple[str, int]:
    """`'appr:42'` → (action='appr', app_id=42). Raises ValueError on bad input."""
    action, _, rest = data.partition(":")
    if not action or not rest:
        raise ValueError(f"malformed callback_data: {data!r}")
    return action, int(rest)


def dry_run_review_keyboard(app_id: int) -> InlineKeyboardMarkup:
    """3 buttons under the dry-run review message."""
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("Approve & Submit Live", callback_data=_cb(ACTION_APPROVE, app_id)),
        ],
        [
            InlineKeyboardButton("Reject", callback_data=_cb(ACTION_REJECT, app_id)),
            InlineKeyboardButton("Edit & Retry", callback_data=_cb(ACTION_EDIT_RETRY, app_id)),
        ],
    ])
