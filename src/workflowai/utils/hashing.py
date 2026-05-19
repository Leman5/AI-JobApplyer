"""Canonical hashing for dedup."""

from __future__ import annotations

import hashlib
import re

_NORMALIZE_RE = re.compile(r"\s+")


def _normalize(s: str) -> str:
    return _NORMALIZE_RE.sub(" ", s.strip().lower())


def canonical_job_hash(*, company: str, title: str, apply_url: str) -> str:
    """Stable sha256 over normalized fields. Same job from different sources collapses to one hash."""
    payload = f"{_normalize(company)}|{_normalize(title)}|{apply_url.strip()}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


_QUESTION_STOPWORDS = {
    "a", "an", "the", "is", "are", "do", "you", "your", "we", "our", "to", "of",
    "for", "and", "or", "in", "on", "at", "with", "what", "how", "why", "when",
    "would", "could", "please", "tell", "us", "about",
}


def question_signature(text: str) -> str:
    """Strip stopwords / punctuation / case to canonicalize 'why are you interested in our company?'
    so it matches 'why do you want to work here?'."""
    cleaned = re.sub(r"[^\w\s]", "", text.lower())
    tokens = [t for t in cleaned.split() if t not in _QUESTION_STOPWORDS and len(t) > 1]
    return " ".join(tokens)
