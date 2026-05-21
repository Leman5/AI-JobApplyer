"""gpt-4o scoring via OpenAI Structured Outputs.

Reads unscored jobs from SQLite, applies the deterministic filter first, then
calls gpt-4o for survivors. Cost expectations: ~$0.005/job after cache warmup;
200 jobs/day ≈ $1.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from dataclasses import dataclass, field
from typing import Any

import structlog

try:
    from openai import APIError, AsyncOpenAI, RateLimitError
except ImportError as e:                            # pragma: no cover
    raise RuntimeError(
        "openai not installed. Run `uv sync --extra llm` to add it."
    ) from e

from workflowai.config import get_settings, load_companies, load_profile
from workflowai.db.dao import CompanyDAO, JobDAO, ScoreDAO, connect
from workflowai.db.migrations import apply_migrations
from workflowai.scoring.filters import FilterVerdict, evaluate_filter
from workflowai.scoring.prompts import SCORE_SCHEMA, build_system_prompt, build_user_message
from workflowai.utils.throttle import get_openai_throttle

log = structlog.get_logger(__name__)

DEFAULT_MODEL = "gpt-4o"
DEFAULT_MAX_TOKENS = 700                            # ~600 needed for output JSON; small buffer

# Phase 6 two-stage scoring: gpt-4o-mini first pass, escalate to gpt-4o only
# when mini's fit_score lands in the borderline band [borderline_min, borderline_max].
# Outside that band, we trust mini.
FIRST_STAGE_MODEL = "gpt-4o-mini"
ESCALATION_MODEL = "gpt-4o"

# Per-million-token pricing (USD). Used for usd_cost calculation.
_PRICING = {
    "gpt-4o":      {"input": 2.50,  "cached": 1.25,  "output": 10.00},
    "gpt-4o-mini": {"input": 0.15,  "cached": 0.075, "output": 0.60},
}


@dataclass
class ScoreResult:
    job_id: int
    decision: str
    fit_score: int
    payload: dict[str, Any]                         # full LLM response (rubric_breakdown, reasons, matched_skills)
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_input_tokens: int = 0
    error: str | None = None

    @property
    def usd_cost(self) -> float:
        """Per-call cost in USD, model-aware so gpt-4o-mini and gpt-4o are both accurate."""
        # Strip ':error' suffix if present
        base_model = self.model.split(":")[0]
        pricing = _PRICING.get(base_model, _PRICING["gpt-4o"])
        non_cached = max(self.prompt_tokens - self.cached_input_tokens, 0)
        return (
            non_cached * (pricing["input"] / 1_000_000)
            + self.cached_input_tokens * (pricing["cached"] / 1_000_000)
            + self.completion_tokens * (pricing["output"] / 1_000_000)
        )


@dataclass
class ScoringSummary:
    total_jobs: int = 0
    filtered_skip: int = 0                           # stage 1 skipped, never hit LLM
    llm_scored: int = 0
    decisions: dict[str, int] = field(default_factory=lambda: {"apply": 0, "review": 0, "skip": 0})
    errors: int = 0
    total_usd: float = 0.0
    cached_tokens_total: int = 0

    def __str__(self) -> str:
        return (
            f"Scoring summary:\n"
            f"  total jobs processed:   {self.total_jobs}\n"
            f"  filtered (no LLM call): {self.filtered_skip}\n"
            f"  LLM-scored:             {self.llm_scored}\n"
            f"  decisions:              apply={self.decisions['apply']} "
            f"review={self.decisions['review']} skip={self.decisions['skip']}\n"
            f"  errors:                 {self.errors}\n"
            f"  cached tokens (sum):    {self.cached_tokens_total:,}\n"
            f"  total spend (USD):      ${self.total_usd:.4f}"
        )


async def score_job(
    client: AsyncOpenAI,
    job: dict[str, Any],
    profile: dict[str, Any],
    company_tier: str | None,
    *,
    model: str = DEFAULT_MODEL,
) -> ScoreResult:
    """Call gpt-4o with Structured Outputs. Always returns a ScoreResult; sets `error`
    on failure (so caller can decide whether to insert into scores table or retry)."""
    system_prompt = build_system_prompt(profile)
    user_msg = build_user_message(job, company_tier)

    # Global throttle: ≥N seconds between any two OpenAI calls in this process
    # (configured via WORKFLOWAI_OPENAI_MIN_CALL_GAP_SECONDS, default 20).
    await get_openai_throttle().acquire()

    try:
        resp = await client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_msg},
            ],
            response_format={"type": "json_schema", "json_schema": SCORE_SCHEMA},
            temperature=0.0,
            max_tokens=DEFAULT_MAX_TOKENS,
        )
    except RateLimitError as e:
        log.warning("scorer.rate_limit", job_id=job["id"], error=str(e))
        return ScoreResult(job_id=int(job["id"]), decision="skip", fit_score=0, payload={},
                           model=model, error=f"rate_limit:{e}")
    except APIError as e:
        log.error("scorer.api_error", job_id=job["id"], error=str(e))
        return ScoreResult(job_id=int(job["id"]), decision="skip", fit_score=0, payload={},
                           model=model, error=f"api_error:{e}")
    except Exception as e:                          # noqa: BLE001
        log.error("scorer.unexpected", job_id=job["id"], error=str(e))
        return ScoreResult(job_id=int(job["id"]), decision="skip", fit_score=0, payload={},
                           model=model, error=f"unexpected:{e}")

    msg = resp.choices[0].message
    raw = msg.content or ""
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as e:
        log.warning("scorer.json_parse_failed", job_id=job["id"], raw_preview=raw[:200])
        return ScoreResult(job_id=int(job["id"]), decision="skip", fit_score=0, payload={},
                           model=model, error=f"json_decode:{e}")

    usage = resp.usage
    cached = 0
    if usage and getattr(usage, "prompt_tokens_details", None) is not None:
        cached = int(getattr(usage.prompt_tokens_details, "cached_tokens", 0) or 0)

    return ScoreResult(
        job_id=int(job["id"]),
        decision=payload.get("decision", "review"),
        fit_score=int(payload.get("fit_score", 0)),
        payload=payload,
        model=model,
        prompt_tokens=int(usage.prompt_tokens) if usage else 0,
        completion_tokens=int(usage.completion_tokens) if usage else 0,
        cached_input_tokens=cached,
    )


async def score_job_two_stage(
    client: AsyncOpenAI,
    job: dict[str, Any],
    profile: dict[str, Any],
    company_tier: str | None,
    *,
    borderline_min: int = 40,
    borderline_max: int = 85,
    first_model: str = FIRST_STAGE_MODEL,
    escalation_model: str = ESCALATION_MODEL,
) -> ScoreResult:
    """Phase 6 two-stage scoring:

    1. Call gpt-4o-mini for the first pass (~5x cheaper).
    2. If mini's fit_score is OUTSIDE [borderline_min, borderline_max], trust it
       and return.
    3. If INSIDE the borderline band, escalate to gpt-4o for a nuanced second look.
       Combine token usage from both calls into one ScoreResult.

    Saves ~70-80% of scoring cost: confident skips (<40) and confident applies (>85)
    never spend gpt-4o tokens. Only the ambiguous middle does."""
    first = await score_job(client, job, profile, company_tier, model=first_model)
    if first.error:
        return first

    # Confident decisions from mini get returned as-is. Apply pricing label
    # 'gpt-4o-mini' so usd_cost is computed correctly.
    if first.fit_score < borderline_min or first.fit_score > borderline_max:
        log.debug("scoring.two_stage.trust_mini",
                   job_id=first.job_id, fit_score=first.fit_score,
                   decision=first.decision)
        return first

    # Borderline — escalate. We pay tokens for BOTH calls in this case, but
    # we record only the escalation result (it's the authoritative score).
    log.info("scoring.two_stage.escalating",
              job_id=first.job_id, mini_fit_score=first.fit_score,
              mini_decision=first.decision)
    escalated = await score_job(client, job, profile, company_tier, model=escalation_model)
    if escalated.error:
        # Fall back to the mini score if escalation errors. Better than
        # losing the row entirely.
        log.warning("scoring.two_stage.escalation_failed",
                     job_id=first.job_id, error=escalated.error)
        return first

    # Roll the mini call's tokens into the escalated result so total_usd
    # accounting reflects what we actually spent on this job.
    escalated.prompt_tokens += first.prompt_tokens
    escalated.cached_input_tokens += first.cached_input_tokens
    escalated.completion_tokens += first.completion_tokens
    escalated.payload.setdefault("two_stage", {})["mini_score"] = first.fit_score
    escalated.payload["two_stage"]["mini_decision"] = first.decision
    return escalated


def _job_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {k: row[k] for k in row.keys()}


def _company_tier_lookup(conn: sqlite3.Connection) -> dict[tuple[str, str], str]:
    """Map (ats_provider, ats_slug) -> tier for all known companies."""
    return {(r["ats_provider"], r["ats_slug"]): r["tier"] for r in conn.execute(
        "SELECT ats_provider, ats_slug, tier FROM companies"
    )}


def _resolve_tier(conn: sqlite3.Connection, job: dict[str, Any],
                   tier_index: dict[tuple[str, str], str]) -> str | None:
    """Try to map this job's company to a tier via companies table.
    First by company_id FK, then by source+source_job_id heuristics."""
    if job.get("company_id"):
        row = conn.execute("SELECT tier FROM companies WHERE id = ?", (job["company_id"],)).fetchone()
        if row:
            return row["tier"]
    # Fallback: many board jobs (RemoteOK / WWR / Arbeitnow / Remotive) have no
    # companies row at all — tier is None and the rubric defaults to "other".
    return None


async def score_unscored_jobs(
    *,
    limit: int = 100,
    model: str = DEFAULT_MODEL,
    concurrency: int = 4,
    use_two_stage: bool = True,
) -> ScoringSummary:
    """Score every job that doesn't yet have a `scores` row. Two-stage funnel:
    deterministic filter → (optional) gpt-4o-mini first pass → gpt-4o escalation
    on borderline scores only.

    Args:
        use_two_stage: if True (default, Phase 6), use mini-then-escalate. If False,
            go straight to `model` for every survivor (legacy behavior, useful for
            comparison runs).
    """
    settings = get_settings()
    apply_migrations(settings.db_path)
    profile = load_profile()

    if not settings.openai_api_key:
        raise RuntimeError(
            "OPENAI_API_KEY not set in .env. Phase 3 requires the OpenAI client."
        )

    client = AsyncOpenAI(api_key=settings.openai_api_key)
    summary = ScoringSummary()
    sem = asyncio.Semaphore(concurrency)

    conn = connect(settings.db_path)
    try:
        jobs = JobDAO.unscored(conn, limit=limit)
        summary.total_jobs = len(jobs)
        tier_index = _company_tier_lookup(conn)

        log.info("scoring.start", total=len(jobs), model=model)

        # ─── stage 1: deterministic filter ─────────────────────────────────
        survivors: list[dict[str, Any]] = []
        survivor_tiers: dict[int, str | None] = {}

        for row in jobs:
            job = _job_to_dict(row)
            tier = _resolve_tier(conn, job, tier_index)
            verdict = evaluate_filter(job, profile, company_tier=tier)
            if verdict.skip:
                payload = verdict.to_score_payload()
                ScoreDAO.insert(
                    conn,
                    job_id=job["id"],
                    fit_score=payload["fit_score"],
                    decision=payload["decision"],
                    reasons=payload["reasons"],
                    model=payload["model"],
                )
                summary.filtered_skip += 1
                summary.decisions["skip"] += 1
            else:
                survivors.append(job)
                survivor_tiers[job["id"]] = tier

        log.info("scoring.stage1_done", survivors=len(survivors), filtered=summary.filtered_skip)

        # ─── stage 2: LLM scoring ──────────────────────────────────────────
        async def _bounded(job: dict[str, Any]) -> ScoreResult:
            async with sem:
                if use_two_stage:
                    return await score_job_two_stage(
                        client, job, profile, survivor_tiers.get(job["id"]),
                        borderline_min=settings.scoring_borderline_min,
                        borderline_max=settings.scoring_borderline_max,
                    )
                return await score_job(
                    client, job, profile, survivor_tiers.get(job["id"]), model=model,
                )

        if survivors:
            results = await asyncio.gather(*(_bounded(j) for j in survivors))
            for r in results:
                if r.error:
                    summary.errors += 1
                    ScoreDAO.insert(
                        conn,
                        job_id=r.job_id,
                        fit_score=0,
                        decision="review",
                        reasons={"error": r.error, "stage": "llm"},
                        model=f"{r.model}:error",
                    )
                    continue
                ScoreDAO.insert(
                    conn,
                    job_id=r.job_id,
                    fit_score=r.fit_score,
                    decision=r.decision,
                    reasons=r.payload,
                    model=r.model,
                    prompt_tokens=r.prompt_tokens,
                    completion_tokens=r.completion_tokens,
                    cached_input_tokens=r.cached_input_tokens,
                )
                summary.llm_scored += 1
                summary.decisions[r.decision] = summary.decisions.get(r.decision, 0) + 1
                summary.total_usd += r.usd_cost
                summary.cached_tokens_total += r.cached_input_tokens
    finally:
        conn.close()
        await client.close()

    log.info("scoring.done", **{k: v for k, v in summary.__dict__.items() if k != "decisions"})
    return summary


# Convenience: re-export the seeding function so a fresh DB doesn't error
def ensure_companies_seeded() -> None:
    from workflowai.db.dao import bulk_seed_companies
    settings = get_settings()
    apply_migrations(settings.db_path)
    conn = connect(settings.db_path)
    try:
        seed = load_companies()
        if seed and CompanyDAO.count(conn) == 0:
            bulk_seed_companies(conn, seed)
    finally:
        conn.close()
