"""Shared pytest fixtures."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from workflowai.db.dao import connect
from workflowai.db.migrations import apply_migrations


@pytest.fixture
def db(tmp_path: Path) -> sqlite3.Connection:
    """Fresh, migrated SQLite DB per test."""
    db_path = tmp_path / "test.db"
    apply_migrations(db_path)
    conn = connect(db_path)
    try:
        yield conn
    finally:
        conn.close()


@pytest.fixture(autouse=True)
def _fast_openai_throttle(request, monkeypatch):
    """Bypass the 20s OpenAI throttle in all tests EXCEPT test_throttle.py itself.

    Production code calls `get_openai_throttle().acquire()` which sleeps for 20s
    by default. In tests we replace it with a no-op so the mocked scorer tests
    don't take minutes. We patch at the import site (scorer module) too, since the
    scorer does `from ...throttle import get_openai_throttle`, which binds the name
    at import time — patching only the source module would be a no-op.
    """
    if "test_throttle.py" in request.node.nodeid:
        return

    class _NoopThrottle:
        min_gap = 0.0
        acquire_count = 0

        async def acquire(self):
            self.acquire_count += 1

    _noop = _NoopThrottle()

    # Patch the source module …
    from workflowai.utils import throttle as _t
    monkeypatch.setattr(_t, "get_openai_throttle", lambda: _noop)
    # … and every import site that consumers have bound at import time.
    # `from ... import get_openai_throttle` captures the reference at import time,
    # so patching the source module alone isn't enough — we have to patch each
    # binding too.
    import workflowai.scoring.scorer as _scorer_mod
    monkeypatch.setattr(_scorer_mod, "get_openai_throttle", lambda: _noop)
    import workflowai.apply.llm as _llm_mod
    monkeypatch.setattr(_llm_mod, "get_openai_throttle", lambda: _noop)
    import workflowai.notifications.response_classifier as _cls_mod
    monkeypatch.setattr(_cls_mod, "get_openai_throttle", lambda: _noop)
