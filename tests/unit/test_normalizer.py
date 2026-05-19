"""Tests for the discovery normalizer — country/remote inference + canonical_hash."""

from __future__ import annotations

from workflowai.discovery.base import RawJob
from workflowai.discovery.normalizer import infer_country, infer_remote, normalize_to_canonical


# ───────────── country inference ─────────────
def test_infer_country_australia():
    assert infer_country("Sydney, NSW, Australia") == "AU"
    assert infer_country("Melbourne, VIC") == "AU"
    assert infer_country("Remote — AU") == "AU"


def test_infer_country_india():
    assert infer_country("Bengaluru, India") == "IN"
    assert infer_country("Pune") == "IN"
    assert infer_country("Hyderabad / Bangalore") == "IN"


def test_infer_country_us_uk():
    assert infer_country("San Francisco, CA") == "US"
    assert infer_country("New York, NY") == "US"
    assert infer_country("London, UK") == "GB"


def test_infer_country_unknown_returns_none():
    assert infer_country("") is None
    assert infer_country("Anywhere") is None
    assert infer_country("Worldwide") is None


# ───────────── remote inference ─────────────
def test_infer_remote_explicit():
    assert infer_remote("Remote — Worldwide") is True
    assert infer_remote("Work from home") is True
    assert infer_remote("Anywhere") is True


def test_infer_remote_hybrid_or_onsite():
    assert infer_remote("Hybrid, Sydney") is False
    assert infer_remote("On-site, Bangalore") is False


def test_infer_remote_unknown():
    assert infer_remote("Sydney") is None              # no remote/onsite hint
    assert infer_remote("") is None


# ───────────── normalize_to_canonical ─────────────
def _raw(**overrides):
    base = dict(
        source="greenhouse",
        source_job_id="123",
        company_name="Anthropic",
        title="AI Engineer",
        apply_url="https://boards.greenhouse.io/anthropic/jobs/123",
        location_text="Sydney, Australia",
    )
    base.update(overrides)
    return RawJob(**base)


def test_normalize_basic_inference():
    out = normalize_to_canonical(_raw())
    assert out["country"] == "AU"
    assert out["company_name"] == "Anthropic"
    assert out["title"] == "AI Engineer"
    assert out["canonical_hash"]                       # non-empty
    assert out["easy_apply_only"] == 0


def test_normalize_respects_explicit_country():
    """If source provided country, don't re-infer."""
    out = normalize_to_canonical(_raw(country="IN", location_text="Sydney"))
    assert out["country"] == "IN"


def test_normalize_remote_explicit_true():
    out = normalize_to_canonical(_raw(remote=True))
    assert out["remote"] == 1


def test_normalize_remote_explicit_false():
    out = normalize_to_canonical(_raw(remote=False))
    assert out["remote"] == 0


def test_normalize_remote_inferred_from_text():
    out = normalize_to_canonical(_raw(location_text="Remote — anywhere"))
    assert out["remote"] == 1


def test_normalize_dedup_hash_stable():
    """Same job from different sources should produce the same canonical_hash."""
    a = normalize_to_canonical(_raw(source="greenhouse"))
    b = normalize_to_canonical(_raw(source="lever",
                                     company_name="  Anthropic  ",
                                     title="AI ENGINEER"))
    assert a["canonical_hash"] == b["canonical_hash"]


def test_normalize_dedup_hash_different_on_url():
    a = normalize_to_canonical(_raw(apply_url="https://x.com/1"))
    b = normalize_to_canonical(_raw(apply_url="https://x.com/2"))
    assert a["canonical_hash"] != b["canonical_hash"]
