"""Tests for the cost-alert tripwire — fires once per threshold per month, no spam."""

from __future__ import annotations

import pytest

from workflowai.notifications.cost_alerts import (
    THRESHOLDS,
    _ensure_table,
    get_already_fired_thresholds,
    maybe_alert,
)


@pytest.mark.asyncio
async def test_no_alert_below_lowest_threshold(db):
    _ensure_table(db)
    v = await maybe_alert(db, current_usd=50.0, cap_usd=200.0, send=False)
    # 50/200 = 25%, below all thresholds
    assert v.fired == []
    assert get_already_fired_thresholds(db) == set()


@pytest.mark.asyncio
async def test_alert_fires_at_50_percent(db):
    _ensure_table(db)
    v = await maybe_alert(db, current_usd=100.0, cap_usd=200.0, send=False)
    assert 50 in v.fired
    assert 50 in get_already_fired_thresholds(db)


@pytest.mark.asyncio
async def test_alert_fires_all_crossed_thresholds_at_once(db):
    """If spend jumps from $0 -> $190 in one go, all 3 thresholds fire
    (50%, 80%, AND 95% — 190/200 = 95% exactly)."""
    _ensure_table(db)
    v = await maybe_alert(db, current_usd=190.0, cap_usd=200.0, send=False)
    assert v.fired == [50, 80, 95]


@pytest.mark.asyncio
async def test_alert_fires_only_50_at_60_percent(db):
    """At 60% only the 50 threshold fires; 80 and 95 are not yet crossed."""
    _ensure_table(db)
    v = await maybe_alert(db, current_usd=120.0, cap_usd=200.0, send=False)
    assert v.fired == [50]


@pytest.mark.asyncio
async def test_alert_does_not_refire_same_month(db):
    _ensure_table(db)
    # First trigger
    v1 = await maybe_alert(db, current_usd=110.0, cap_usd=200.0, send=False)
    assert 50 in v1.fired
    # Same call again should not refire
    v2 = await maybe_alert(db, current_usd=110.0, cap_usd=200.0, send=False)
    assert v2.fired == []
    # Bump to 80%: only 80 fires (50 stays silent)
    v3 = await maybe_alert(db, current_usd=170.0, cap_usd=200.0, send=False)
    assert v3.fired == [80]


@pytest.mark.asyncio
async def test_alert_handles_zero_cap(db):
    """If cap is 0, we just return empty — don't divide by zero."""
    v = await maybe_alert(db, current_usd=10.0, cap_usd=0.0, send=False)
    assert v.fired == []


def test_thresholds_are_ascending():
    """Code assumes ascending order for the fired-first-time logic."""
    assert list(THRESHOLDS) == sorted(THRESHOLDS)
