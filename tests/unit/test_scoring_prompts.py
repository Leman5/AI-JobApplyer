"""Tests for prompt construction + JSON schema shape.
Doesn't hit OpenAI — purely string/schema verification."""

from __future__ import annotations

from workflowai.scoring.prompts import (
    SCORE_SCHEMA,
    SYSTEM_RUBRIC,
    _slim_profile,
    build_system_prompt,
    build_user_message,
)


SAMPLE_PROFILE = {
    "identity": {"full_name": "Test User", "email": "test@test.com"},   # should be dropped
    "target": {
        "titles": ["AI Engineer"],
        "locations": [{"country": "AU"}],
    },
    "work_authorization": {"australia": {"requires_sponsorship": False}},
    "experience": {
        "years_total": 4,
        "years_ai_specific": 4,
        "summary": "AI engineer summary",
        "highlights": ["MetricStream chatbot"],
        "skills": {"primary": ["Python", "LangChain"]},
        "work_history": [
            {"role": "AI Engineer", "company": "Coditas", "start": "2025-09",
             "end": "Present", "location": "Pune"},  # location should be dropped
        ],
    },
    "compensation": {
        "expected_aud_annual": 110000,         # should NOT appear in slim
        "minimum_aud_annual": 100000,          # should appear
        "minimum_inr_annual": 2700000,
    },
    "guardrails": {
        "hard_no_companies": ["Coditas"],
        "max_apps_per_day": 10,                # should be dropped
    },
    "answers": {                               # whole section should be dropped
        "cover_letter_template": "Dear team...",
    },
}


# ─── slim profile drops contact info, keeps scoring-relevant fields ─────
def test_slim_drops_identity():
    slim = _slim_profile(SAMPLE_PROFILE)
    assert "identity" not in slim


def test_slim_drops_answers():
    slim = _slim_profile(SAMPLE_PROFILE)
    assert "answers" not in slim


def test_slim_keeps_target_and_work_auth():
    slim = _slim_profile(SAMPLE_PROFILE)
    assert "target" in slim
    assert "work_authorization" in slim


def test_slim_keeps_only_minimum_salaries():
    slim = _slim_profile(SAMPLE_PROFILE)
    assert "minimum_aud_annual" in slim["compensation"]
    assert "minimum_inr_annual" in slim["compensation"]
    assert "expected_aud_annual" not in slim["compensation"]


def test_slim_keeps_only_hard_no_companies():
    slim = _slim_profile(SAMPLE_PROFILE)
    assert slim["guardrails"] == {"hard_no_companies": ["Coditas"]}


def test_slim_work_history_drops_location():
    slim = _slim_profile(SAMPLE_PROFILE)
    wh = slim["experience"]["work_history"][0]
    assert wh == {"role": "AI Engineer", "company": "Coditas",
                  "start": "2025-09", "end": "Present"}


# ─── system prompt contains rubric + serialized profile ─────────────────
def test_build_system_prompt_includes_rubric():
    prompt = build_system_prompt(SAMPLE_PROFILE)
    assert "Title match" in prompt
    assert "Skills overlap" in prompt
    assert "JobFitScore" in prompt or "decision" in prompt   # rubric mentions both


def test_build_system_prompt_includes_profile_json():
    prompt = build_system_prompt(SAMPLE_PROFILE)
    assert "CANDIDATE PROFILE (JSON):" in prompt
    assert "AI Engineer" in prompt
    assert "MetricStream" in prompt


def test_build_system_prompt_stable_across_calls():
    """Critical for caching: identical input → identical prompt string."""
    a = build_system_prompt(SAMPLE_PROFILE)
    b = build_system_prompt(SAMPLE_PROFILE)
    assert a == b


# ─── user message renders job correctly ─────────────────────────────────
def test_build_user_message_includes_company_tier():
    msg = build_user_message(
        {"company_name": "Stripe", "title": "AI Eng", "country": "AU", "remote": 1,
         "description": "Build cool AI."},
        company_tier="big_product_global",
    )
    assert "Stripe" in msg
    assert "AU" in msg
    assert "COMPANY_TIER: big_product_global" in msg


def test_build_user_message_truncates_long_description():
    long = "x" * 10000
    msg = build_user_message({"description": long, "title": "AI", "company_name": "C"}, None)
    assert len(msg) < 9000
    assert "truncated" in msg


def test_build_user_message_handles_unknown_tier():
    msg = build_user_message({"title": "AI", "company_name": "C"}, None)
    assert "COMPANY_TIER: other" in msg


def test_build_user_message_renders_salary_band():
    msg = build_user_message(
        {"title": "AI", "company_name": "C", "salary_min": 100000,
         "salary_max": 150000, "salary_currency": "AUD"},
        None,
    )
    assert "100000-150000 AUD" in msg


# ─── output JSON schema has the right shape ─────────────────────────────
def test_schema_strict_mode():
    assert SCORE_SCHEMA["strict"] is True


def test_schema_required_fields():
    required = set(SCORE_SCHEMA["schema"]["required"])
    assert required == {"fit_score", "decision", "rubric_breakdown", "reasons", "matched_skills"}


def test_schema_decision_enum():
    enum = SCORE_SCHEMA["schema"]["properties"]["decision"]["enum"]
    assert set(enum) == {"apply", "skip", "review"}


def test_schema_rubric_breakdown_keys():
    rb = SCORE_SCHEMA["schema"]["properties"]["rubric_breakdown"]
    keys = set(rb["properties"].keys())
    assert keys == {"title_match", "skills_overlap", "location_policy_fit",
                    "seniority", "salary", "hard_no_penalty", "visa_blocker"}


def test_schema_score_ranges():
    props = SCORE_SCHEMA["schema"]["properties"]
    assert props["fit_score"]["minimum"] == 0
    assert props["fit_score"]["maximum"] == 100

    rb_props = props["rubric_breakdown"]["properties"]
    assert rb_props["title_match"]["maximum"] == 25
    assert rb_props["skills_overlap"]["maximum"] == 25
    assert rb_props["location_policy_fit"]["maximum"] == 15
    assert rb_props["seniority"]["maximum"] == 10
    assert rb_props["salary"]["maximum"] == 10
    assert rb_props["hard_no_penalty"]["maximum"] == 15


# ─── caching hygiene ─────────────────────────────────────────────────────
def test_rubric_alone_is_substantial():
    """The cached prefix is `rubric + serialized profile`. The rubric alone should be
    the bulk of stable bytes — if it shrinks below ~3000 chars, the cache hit ratio
    depends entirely on profile size, which is fragile."""
    assert len(SYSTEM_RUBRIC) > 3000, (
        f"SYSTEM_RUBRIC is only {len(SYSTEM_RUBRIC)} chars — risk of caching not kicking in "
        f"for users with minimal profiles."
    )


def test_system_prompt_with_realistic_profile_caches():
    """OpenAI auto-cache requires ≥1024 tokens (~4096 chars at ~4 char/token).
    Verify a realistic profile (like Leman's filled profile.yaml) clears the threshold."""
    realistic_profile = {
        **SAMPLE_PROFILE,
        "experience": {
            **SAMPLE_PROFILE["experience"],
            "highlights": [
                "Built MetricStream's GRC platform assistant chatbot",
                "Designed RAG-based service desk ticket resolution on Azure OpenAI",
                "Led multi-agent AI system design + deployment using CrewAI, Mastra, AutoGen",
                "Fine-tuned ModernBERT embeddings for Indian legal corpus",
                "Built RAG-based university-stakeholder chat application",
                "At UNSW: designed AI/CV/NN coursework for 5,000+ students",
                "At TCS: built early-stage QA + document summarization tools",
            ],
            "skills": {
                "primary": ["Python", "LangChain", "LangGraph", "RAG", "GenAI",
                            "Agentic AI", "OpenAI", "Azure OpenAI", "Amazon Bedrock"],
                "llm": ["GPT-4o", "GPT-5", "Azure OpenAI", "Amazon Bedrock", "LangChain",
                        "LangGraph", "Mastra", "CrewAI", "AutoGen", "MCP", "LiteLLM",
                        "Weaviate", "FAISS", "RAG", "fine-tuning", "prompt engineering",
                        "evals", "Langfuse", "embeddings", "BERT", "DistilBERT",
                        "ModernBERT", "GPT-3", "Ollama", "HuggingFace"],
                "secondary": ["SQL", "Java", "PyTorch", "TensorFlow", "FastAPI",
                              "TypeScript", "AWS", "Azure", "PostgreSQL", "MongoDB"],
            },
        },
    }
    prompt = build_system_prompt(realistic_profile)
    assert len(prompt) > 4096, (
        f"system prompt with realistic profile is only {len(prompt)} chars — "
        f"OpenAI auto-cache (≥1024 tokens ≈ 4096 chars) won't kick in"
    )


def test_rubric_starts_with_stable_anchor():
    """Cache keys on prefix — first 200 chars should be stable."""
    assert SYSTEM_RUBRIC.startswith("You are a job-fit scoring assistant")
