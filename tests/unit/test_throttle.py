"""Tests for the global async throttle.

We use a tiny gap (0.1s) for speed; tests verify the throttle's *behavior*
(spacing between successive acquires), not the real 20s production value.
"""

from __future__ import annotations

import asyncio
import time

import pytest

from workflowai.utils.throttle import AsyncMinGapThrottle, reset_openai_throttle_for_tests


@pytest.fixture(autouse=True)
def _reset_throttle():
    reset_openai_throttle_for_tests()
    yield
    reset_openai_throttle_for_tests()


@pytest.mark.asyncio
async def test_first_acquire_is_immediate():
    t = AsyncMinGapThrottle(min_gap_seconds=0.5)
    start = time.monotonic()
    await t.acquire()
    elapsed = time.monotonic() - start
    assert elapsed < 0.1, f"first acquire should be immediate, took {elapsed:.3f}s"


@pytest.mark.asyncio
async def test_second_acquire_waits_min_gap():
    t = AsyncMinGapThrottle(min_gap_seconds=0.2)
    await t.acquire()
    start = time.monotonic()
    await t.acquire()
    elapsed = time.monotonic() - start
    # Allow 30 ms scheduler jitter under load
    assert 0.18 <= elapsed <= 0.5, f"second acquire should wait ~0.2s, took {elapsed:.3f}s"


@pytest.mark.asyncio
async def test_concurrent_acquires_serialize():
    """Two concurrent acquires should still respect the gap → total time ≥ 2*gap."""
    t = AsyncMinGapThrottle(min_gap_seconds=0.15)
    start = time.monotonic()
    await asyncio.gather(t.acquire(), t.acquire(), t.acquire())
    elapsed = time.monotonic() - start
    # 3 acquires, gap=0.15: first immediate, then 0.15, then 0.15 → ~0.30s minimum
    assert elapsed >= 0.28, f"3 concurrent acquires should take ≥2*gap, took {elapsed:.3f}s"
    assert t.acquire_count == 3


@pytest.mark.asyncio
async def test_acquire_count_increments():
    t = AsyncMinGapThrottle(min_gap_seconds=0.01)
    for _ in range(5):
        await t.acquire()
    assert t.acquire_count == 5


@pytest.mark.asyncio
async def test_zero_gap_means_no_throttling():
    t = AsyncMinGapThrottle(min_gap_seconds=0.0)
    start = time.monotonic()
    for _ in range(10):
        await t.acquire()
    elapsed = time.monotonic() - start
    assert elapsed < 0.05, f"zero-gap throttle should not delay, took {elapsed:.3f}s"


@pytest.mark.asyncio
async def test_singleton_lazy_init():
    """get_openai_throttle should return the same instance on repeated calls."""
    from workflowai.utils.throttle import get_openai_throttle
    a = get_openai_throttle()
    b = get_openai_throttle()
    assert a is b


@pytest.mark.asyncio
async def test_singleton_reads_settings():
    """The singleton's gap should come from Settings.openai_min_call_gap_seconds."""
    from workflowai.utils.throttle import get_openai_throttle
    throttle = get_openai_throttle()
    # Default in Settings is 20.0
    assert throttle.min_gap == 20.0
