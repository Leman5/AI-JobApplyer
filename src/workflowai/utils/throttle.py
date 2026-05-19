"""Global async throttle: guarantees a minimum gap between successive awaits
across all concurrent tasks.

Used by the scorer (and Phase 4 form-filler) to space out OpenAI API calls
regardless of how many concurrent worker tasks are running. The user requested
this constraint on 2026-05-11 — every OpenAI call must be ≥20s apart from the
previous one.
"""

from __future__ import annotations

import asyncio
import time

import structlog

log = structlog.get_logger(__name__)


class AsyncMinGapThrottle:
    """Acquire returns only after enough time has elapsed since the last acquire.

    Process-wide singleton expected — instantiate once at module level and reuse.
    Thread-safe within asyncio (uses an asyncio.Lock under the hood).
    """

    def __init__(self, min_gap_seconds: float, *, name: str = "openai"):
        self.min_gap = float(min_gap_seconds)
        self.name = name
        self._last_call_monotonic: float = 0.0
        self._lock = asyncio.Lock()
        self._acquire_count = 0

    async def acquire(self) -> None:
        """Wait until min_gap has elapsed since the previous acquire, then proceed."""
        async with self._lock:
            now = time.monotonic()
            elapsed = now - self._last_call_monotonic if self._last_call_monotonic else self.min_gap
            wait = self.min_gap - elapsed
            if wait > 0 and self._last_call_monotonic > 0:
                log.debug("throttle.sleep", name=self.name,
                           wait_seconds=round(wait, 2), count=self._acquire_count)
                await asyncio.sleep(wait)
            # Record the time AT THE POINT we release, so the next caller measures
            # from when the previous call started its API request (worst case: tighter
            # spacing). This is intentional — we want at least `min_gap` between the
            # *start* of each call, not between end-of-previous and start-of-next.
            self._last_call_monotonic = time.monotonic()
            self._acquire_count += 1

    @property
    def acquire_count(self) -> int:
        return self._acquire_count


# ─── module-level singletons ────────────────────────────────────────────
# Phase 3 + Phase 4 both import this. Created lazily so import order doesn't matter.

_openai_throttle: AsyncMinGapThrottle | None = None


def get_openai_throttle() -> AsyncMinGapThrottle:
    """Return the process-wide OpenAI throttle. Reads `openai_min_call_gap_seconds`
    from Settings on first call."""
    global _openai_throttle
    if _openai_throttle is None:
        from workflowai.config import get_settings
        gap = get_settings().openai_min_call_gap_seconds
        _openai_throttle = AsyncMinGapThrottle(min_gap_seconds=gap, name="openai")
        log.info("throttle.initialized", min_gap_seconds=gap)
    return _openai_throttle


def reset_openai_throttle_for_tests() -> None:
    """Drop the singleton (so each test can re-init with its own gap)."""
    global _openai_throttle
    _openai_throttle = None
