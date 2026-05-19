"""Telegram bot client for sending all user-facing notifications.

Replaces the prior plan's Gmail-SMTP flow. One bot, one chat_id (the user's own
chat with the bot). Reply_watcher polls separately for incoming messages.

Usage:
    bot = get_bot()
    await bot.send_text("hello")
    await bot.send_photo_with_buttons(path, caption, dry_run_review_keyboard(42))
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable

import structlog
from telegram import Bot, InlineKeyboardMarkup, InputMediaPhoto

from workflowai.config import get_settings

log = structlog.get_logger(__name__)


class TelegramBot:
    """Wraps python-telegram-bot's Bot with the project's chat_id baked in.

    Methods are async — call from asyncio code or `asyncio.run()`.
    """

    def __init__(self, token: str, chat_id: str | int):
        self.token = token
        self.chat_id = str(chat_id)
        self._bot: Bot | None = None

    def _get_bot(self) -> Bot:
        if self._bot is None:
            self._bot = Bot(token=self.token)
        return self._bot

    async def send_text(self, text: str, *, parse_mode: str | None = None,
                         keyboard: InlineKeyboardMarkup | None = None) -> int:
        """Plain text message. Returns message_id."""
        msg = await self._get_bot().send_message(
            chat_id=self.chat_id,
            text=text,
            parse_mode=parse_mode,
            reply_markup=keyboard,
        )
        log.info("telegram.send_text", chat_id=self.chat_id, message_id=msg.message_id,
                  text_preview=text[:80])
        return msg.message_id

    async def send_photo(self, photo_path: Path | str, *, caption: str | None = None,
                          parse_mode: str | None = None,
                          keyboard: InlineKeyboardMarkup | None = None) -> int:
        """Single photo with optional caption + inline keyboard. Returns message_id."""
        path = Path(photo_path)
        if not path.exists():
            raise FileNotFoundError(f"telegram.send_photo: {path}")
        with path.open("rb") as fh:
            msg = await self._get_bot().send_photo(
                chat_id=self.chat_id,
                photo=fh,
                caption=caption,
                parse_mode=parse_mode,
                reply_markup=keyboard,
            )
        log.info("telegram.send_photo", chat_id=self.chat_id, message_id=msg.message_id,
                  path=str(path), caption_preview=(caption or "")[:80])
        return msg.message_id

    async def send_album(self, photo_paths: Iterable[Path | str], *,
                          caption: str | None = None) -> list[int]:
        """Send up to 10 photos as a media group (album). Caption attaches to the
        first photo. Returns list of message_ids."""
        paths = [Path(p) for p in photo_paths]
        if not paths:
            return []
        if len(paths) > 10:
            log.warning("telegram.send_album.truncated", count=len(paths))
            paths = paths[:10]

        for p in paths:
            if not p.exists():
                raise FileNotFoundError(f"telegram.send_album: {p}")

        media: list[InputMediaPhoto] = []
        opened_files: list = []
        try:
            for i, p in enumerate(paths):
                fh = p.open("rb")
                opened_files.append(fh)
                kwargs = {"media": fh}
                if i == 0 and caption:
                    kwargs["caption"] = caption[:1024]
                media.append(InputMediaPhoto(**kwargs))

            messages = await self._get_bot().send_media_group(
                chat_id=self.chat_id,
                media=media,
            )
        finally:
            for fh in opened_files:
                fh.close()

        ids = [m.message_id for m in messages]
        log.info("telegram.send_album", chat_id=self.chat_id, count=len(paths),
                  message_ids=ids)
        return ids

    async def send_document(self, file_path: Path | str, *,
                             caption: str | None = None) -> int:
        """For sending long agent step traces as .txt attachments (caption messages
        max 1024 chars; long content goes in a document)."""
        path = Path(file_path)
        with path.open("rb") as fh:
            msg = await self._get_bot().send_document(
                chat_id=self.chat_id,
                document=fh,
                caption=caption,
            )
        return msg.message_id


# ─── module-level singleton ────────────────────────────────────────────
_bot: TelegramBot | None = None


def get_bot() -> TelegramBot:
    """Process-wide bot. Reads token + chat_id from Settings on first call.
    Raises RuntimeError if credentials aren't set in .env."""
    global _bot
    if _bot is None:
        s = get_settings()
        if not s.telegram_bot_token or not s.telegram_chat_id:
            raise RuntimeError(
                "TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be set in .env. "
                "See README 'Telegram bot setup'."
            )
        _bot = TelegramBot(token=s.telegram_bot_token, chat_id=s.telegram_chat_id)
    return _bot


def reset_bot_for_tests() -> None:
    global _bot
    _bot = None
