"""Settings (env vars) and profile/companies YAML loaders.

Env vars come from `.env` (gitignored). Profile is `profile.yaml`.
Run `python -m workflowai.config --print` to see resolved settings.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """All runtime configuration. Reads from env or `.env`."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        env_prefix="WORKFLOWAI_",
        extra="ignore",
        case_sensitive=False,
    )

    # Paths (relative to project root unless absolute)
    db_path: Path = Field(default=PROJECT_ROOT / "data" / "workflow.db")
    profile_path: Path = Field(default=PROJECT_ROOT / "profile.yaml")
    companies_path: Path = Field(default=PROJECT_ROOT / "companies.yaml")
    chrome_profile_dir: Path = Field(default=PROJECT_ROOT / "data" / "chrome-profile")
    screenshots_dir: Path = Field(default=PROJECT_ROOT / "data" / "screenshots")
    logs_dir: Path = Field(default=PROJECT_ROOT / "data" / "logs")
    resumes_dir: Path = Field(default=PROJECT_ROOT / "data" / "resumes")

    # Mode
    mode: Literal["dry_run", "live"] = "dry_run"

    # Hard limits
    max_apps_per_day: int = 10
    max_apps_per_company_per_30d: int = 1
    # max_steps lowered from 40 → 25 in Phase 6: caps stuck-loop bleed on hostile
    # forms (react-select etc.). Real applications rarely need more than 20 steps.
    max_steps_per_application: int = 25
    linkedin_max_searches_per_day: int = 3
    linkedin_max_jobs_per_day: int = 50

    # LinkedIn discovery off-switch (Phase 6). Default off because we observed
    # checkpoint pauses with only 2 jobs scraped over 6 days. Flip via
    # WORKFLOWAI_LINKEDIN_ENABLED=true in .env once we want to re-test.
    linkedin_enabled: bool = False

    # Two-stage scoring band (Phase 6). gpt-4o-mini first pass; escalate to
    # gpt-4o only when mini's fit_score lands in [borderline_min, borderline_max].
    # Outside this band we trust mini and skip the gpt-4o call.
    scoring_borderline_min: int = 40
    scoring_borderline_max: int = 85

    # OpenAI throttle — user-requested 2026-05-11: every OpenAI call must be ≥N seconds
    # apart globally (process-wide), regardless of worker concurrency. Trades wall-clock
    # speed for safety against TPM rate limits. Lower this once on a higher OpenAI tier.
    openai_min_call_gap_seconds: float = 20.0

    # Logging
    log_level: str = "INFO"

    # Secrets — read from real env names too (not just WORKFLOWAI_ prefixed)
    openai_api_key: str | None = Field(default=None, alias="OPENAI_API_KEY")
    telegram_bot_token: str | None = Field(default=None, alias="TELEGRAM_BOT_TOKEN")
    telegram_chat_id: str | None = Field(default=None, alias="TELEGRAM_CHAT_ID")

    @property
    def secrets_present(self) -> dict[str, bool]:
        """Quick health check — what's wired up."""
        return {
            "openai": bool(self.openai_api_key),
            "telegram_bot": bool(self.telegram_bot_token),
            "telegram_chat": bool(self.telegram_chat_id),
        }


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def load_profile(path: Path | str | None = None) -> dict[str, Any]:
    """Read profile.yaml as a plain dict."""
    p = Path(path) if path else get_settings().profile_path
    if not p.exists():
        raise FileNotFoundError(f"profile.yaml not found at {p}. Copy from the template and fill it in.")
    with p.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def load_companies(path: Path | str | None = None) -> list[dict[str, Any]]:
    """Read companies.yaml and return the `companies` list."""
    p = Path(path) if path else get_settings().companies_path
    if not p.exists():
        return []
    with p.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return data.get("companies", [])


def main() -> None:
    """`python -m workflowai.config --print`"""
    s = get_settings()
    print("=== Settings ===")
    print(f"  db_path:           {s.db_path}")
    print(f"  profile_path:      {s.profile_path}")
    print(f"  companies_path:    {s.companies_path}")
    print(f"  chrome_profile:    {s.chrome_profile_dir}")
    print(f"  mode:              {s.mode}")
    print(f"  max_apps_per_day:  {s.max_apps_per_day}")
    print(f"  log_level:         {s.log_level}")
    print()
    print("=== Secrets present ===")
    for name, present in s.secrets_present.items():
        marker = "OK " if present else "-- "
        print(f"  [{marker}] {name}")
    print()
    print("=== Profile ===")
    try:
        profile = load_profile()
        print(f"  loaded: {len(profile)} top-level keys -> {sorted(profile.keys())}")
    except FileNotFoundError as e:
        print(f"  ✗ {e}")
    print()
    print("=== Companies ===")
    companies = load_companies()
    print(f"  loaded: {len(companies)} entries")


if __name__ == "__main__":
    main()
