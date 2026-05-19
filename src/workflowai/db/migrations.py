"""Apply schema.sql to the SQLite database. Idempotent — every CREATE uses IF NOT EXISTS.

Run as: `uv run python -m workflowai.db.migrations`
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_PATH = Path(__file__).parent / "schema.sql"


def apply_migrations(db_path: str | Path) -> None:
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)

    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")

    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(schema_sql)
        conn.commit()
    finally:
        conn.close()


def main() -> None:
    from workflowai.config import get_settings

    settings = get_settings()
    apply_migrations(settings.db_path)
    print(f"Migrations applied to {settings.db_path}")


if __name__ == "__main__":
    main()
