"""Streamlit dashboard. Phase 1 ships the pipeline view with zero counts;
later phases bolt on review_queue, analytics, companies, question_bank, logs.

Run: `uv run streamlit run src/workflowai/dashboard/app.py`
"""

from __future__ import annotations

from pathlib import Path

import streamlit as st

from workflowai.config import get_settings, load_companies, load_profile
from workflowai.db import (
    ApplicationDAO,
    CompanyDAO,
    JobDAO,
    QuestionBankDAO,
    ResponseDAO,
    ScoreDAO,
    apply_migrations,
    connect,
)


def _ensure_db(db_path: Path) -> None:
    """Make sure schema is applied so the dashboard can show empty state without errors."""
    if not db_path.exists():
        apply_migrations(db_path)


def _phase_status() -> dict[str, str]:
    """Surface which capabilities are wired up — drives the prerequisites checklist on the home page."""
    settings = get_settings()
    secrets = settings.secrets_present

    profile_ok = False
    profile_filled = False
    try:
        profile = load_profile()
        profile_ok = bool(profile)
        profile_filled = bool(profile.get("identity", {}).get("full_name"))
    except FileNotFoundError:
        pass

    companies_count = len(load_companies())

    return {
        "OpenAI key in .env": "✅" if secrets["openai"] else "❌",
        "Telegram bot token in .env": "✅" if secrets["telegram_bot"] else "❌",
        "Telegram chat id in .env": "✅" if secrets["telegram_chat"] else "❌",
        "profile.yaml exists": "✅" if profile_ok else "❌",
        "profile.yaml has identity.full_name": "✅" if profile_filled else "⚠️ template not filled in",
        "companies.yaml seeded": "✅" if companies_count > 0 else "❌",
    }


def main() -> None:
    st.set_page_config(page_title="workflowAI", page_icon="💼", layout="wide")

    settings = get_settings()
    _ensure_db(settings.db_path)

    st.title("💼 workflowAI")
    st.caption(f"Mode: **{settings.mode}** · DB: `{settings.db_path}` · Daily cap: {settings.max_apps_per_day}")

    # ─── Pipeline numbers ─────────────────────────────────────────────────
    with connect(settings.db_path) as conn:
        jobs_7d = JobDAO.count_recent(conn, days=7)
        decisions = ScoreDAO.decision_breakdown(conn)
        apps_today = ApplicationDAO.count_today(conn)
        pending_review = len(ApplicationDAO.pending_review(conn))
        responses_7d = ResponseDAO.count_recent(conn, days=7)
        companies_active = CompanyDAO.count(conn)
        questions_known = len(QuestionBankDAO.all(conn))

    st.subheader("Pipeline (last 7 days)")
    cols = st.columns(6)
    cols[0].metric("Companies tracked", companies_active)
    cols[1].metric("Jobs discovered", jobs_7d)
    cols[2].metric("Scored: apply", decisions.get("apply", 0))
    cols[3].metric("Applications today", apps_today)
    cols[4].metric("Pending review", pending_review)
    cols[5].metric("Recruiter responses", responses_7d)

    # Scoring breakdown — surfaces filter vs LLM signal so the user can see why so
    # few jobs ever reach "apply" without digging into SQL.
    st.subheader("Scoring funnel")
    with connect(settings.db_path) as conn:
        total_jobs = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
        filtered = conn.execute("SELECT COUNT(*) FROM scores WHERE model = 'filter'").fetchone()[0]
        llm_scored = conn.execute("SELECT COUNT(*) FROM scores WHERE model LIKE 'gpt-%' AND model NOT LIKE '%error%'").fetchone()[0]
        unscored = total_jobs - filtered - llm_scored
        llm_decisions = dict(conn.execute(
            "SELECT decision, COUNT(*) FROM scores WHERE model LIKE 'gpt-%' AND model NOT LIKE '%error%' GROUP BY decision"
        ).fetchall())
        # Phase 6 model-aware spend math — same SQL pattern as digest_builder.
        # Total = scoring (gpt-4o + gpt-4o-mini) + apply (sum of applications.llm_cost_usd).
        scoring_spend = conn.execute("""
            SELECT COALESCE(SUM(
              CASE WHEN model LIKE 'gpt-4o-mini%'
                   THEN (prompt_tokens - COALESCE(cached_input_tokens,0)) * 0.15e-6
                        + COALESCE(cached_input_tokens,0) * 0.075e-6
                        + COALESCE(completion_tokens,0) * 0.60e-6
                   ELSE (prompt_tokens - COALESCE(cached_input_tokens,0)) * 2.50e-6
                        + COALESCE(cached_input_tokens,0) * 1.25e-6
                        + COALESCE(completion_tokens,0) * 10.00e-6
              END
            ), 0) FROM scores WHERE model LIKE 'gpt-%' AND model NOT LIKE '%error%'
        """).fetchone()[0]
        apply_spend = conn.execute(
            "SELECT COALESCE(SUM(llm_cost_usd), 0) FROM applications"
        ).fetchone()[0]
        total_spend = scoring_spend + apply_spend
        cached_total = conn.execute("SELECT COALESCE(SUM(cached_input_tokens),0) FROM scores").fetchone()[0]

    cols = st.columns(6)
    cols[0].metric("Total jobs", total_jobs)
    cols[1].metric("Stage 1 filtered", filtered)
    cols[2].metric("LLM scored", llm_scored)
    cols[3].metric("LLM: apply", llm_decisions.get("apply", 0))
    cols[4].metric("LLM: review", llm_decisions.get("review", 0))
    cols[5].metric("Unscored", unscored)

    cols = st.columns(3)
    cols[0].metric("Cached tokens (sum)", f"{cached_total:,}")
    cols[1].metric("OpenAI spend (USD)", f"${total_spend:.4f}")
    cols[2].metric("LLM: skip", llm_decisions.get("skip", 0))

    st.divider()

    # ─── Setup checklist ──────────────────────────────────────────────────
    st.subheader("Setup checklist")
    status = _phase_status()
    for label, marker in status.items():
        st.markdown(f"- {marker} {label}")

    if not all(s.startswith("✅") for s in status.values()):
        st.info(
            "⏳ Some setup items are still pending. See the README for the 5-step prerequisites walkthrough. "
            "The system will start producing applications once everything is ✅ and Phase 2 (discovery) is built."
        )

    st.divider()

    # ─── Question bank preview ────────────────────────────────────────────
    if questions_known > 0:
        st.subheader(f"Question bank ({questions_known} answers learned)")
        with connect(settings.db_path) as conn:
            rows = QuestionBankDAO.all(conn)[:20]
        st.dataframe(
            [{"question": r["question_text"], "answer": r["answer"][:120],
              "uses": r["uses"], "source": r["source"]} for r in rows],
            hide_index=True, use_container_width=True,
        )
    else:
        st.subheader("Question bank")
        st.caption("No answers learned yet. The agent will populate this from `profile.yaml.answers` and your Telegram replies starting in Phase 4.")

    st.divider()

    # ─── Review queue (Phase 4) ─────────────────────────────────────────────
    st.subheader("Review queue")
    with connect(settings.db_path) as conn:
        review_rows = ApplicationDAO.pending_review(conn)
    if not review_rows:
        st.caption("No applications waiting on your review. Drya-run agent will populate this after each run.")
    else:
        for row in review_rows:
            with st.expander(f"app#{row['id']}  |  {row['title']}  @  {row['company_name']}  "
                             f"(started {row['started_at']})"):
                st.markdown(f"**Apply URL:** {row['apply_url']}")
                st.markdown(f"**Status:** `{row['status']}`")
                st.markdown(f"**Screenshots dir:** `{row['screenshot_dir']}`")
                if row["cover_letter"]:
                    st.markdown("**Cover letter:**")
                    st.code(row["cover_letter"], language="text")
                # Surface the latest screenshots
                if row["screenshot_dir"]:
                    screenshot_dir = Path(row["screenshot_dir"])
                    if screenshot_dir.exists():
                        shots = sorted(screenshot_dir.glob("*.png"))[-4:]
                        if shots:
                            st.image([str(p) for p in shots], width=300,
                                      caption=[p.name for p in shots])
                st.caption("To approve or reject, tap the buttons in the Telegram message for this app.")

    st.divider()

    # ─── Today's apps ───────────────────────────────────────────────────────
    st.subheader("Today's applications")
    with connect(settings.db_path) as conn:
        today_rows = list(conn.execute(
            """
            SELECT a.id, a.status, a.mode, a.started_at, a.finished_at,
                   j.title, j.company_name, j.country
            FROM applications a JOIN jobs j ON a.job_id = j.id
            WHERE date(a.started_at) = date('now')
            ORDER BY a.started_at DESC
            """,
        ))
    if today_rows:
        st.dataframe(
            [{"app_id": r["id"], "status": r["status"], "mode": r["mode"],
              "company": r["company_name"], "title": r["title"],
              "country": r["country"], "started": r["started_at"]}
             for r in today_rows],
            hide_index=True, use_container_width=True,
        )
    else:
        st.caption("No applications today.")

    st.divider()
    st.caption(
        "Plan: `C:\\Users\\Coditas-Admin\\.claude\\plans\\tell-me-all-the-sequential-avalanche.md`"
    )


if __name__ == "__main__":
    main()
else:
    # Streamlit runs the script as __main__-equivalent; calling main() once is fine.
    main()
