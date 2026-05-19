"""Classify a recruiter email as rejection / screening_request / interview_invite /
offer / autoreply / other.

Uses gpt-4o-mini (cheap enough that we don't bother batching) via OpenAI's
Structured Outputs. Every call goes through the global 20s OpenAI throttle, same
as scoring and form-filling.

A few classifications are obvious from sender + subject alone (autoreply,
mass rejection templates) — we run a deterministic pre-filter to skip the LLM
on those, saving time and cost.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

import structlog
from openai import AsyncOpenAI

from workflowai.utils.throttle import get_openai_throttle

log = structlog.get_logger(__name__)

CLASSIFIER_MODEL = "gpt-4o-mini"                    # cheaper for this simple multiclass
CLASSIFIER_MAX_TOKENS = 200

CLASSES = ["rejection", "screening_request", "interview_invite", "offer", "autoreply", "other"]

CLASSIFIER_SCHEMA = {
    "name": "RecruiterResponseClassification",
    "strict": True,
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "classification": {
                "type": "string",
                "enum": CLASSES,
                "description": "The category the email falls into.",
            },
            "confidence": {
                "type": "number",
                "minimum": 0,
                "maximum": 1,
                "description": "0-1 self-rated confidence.",
            },
            "reason": {
                "type": "string",
                "description": "1-line justification, ≤100 chars.",
            },
        },
        "required": ["classification", "confidence", "reason"],
    },
}

SYSTEM_PROMPT = (
    "You classify recruiter/employer emails that a candidate received after applying for "
    "a job. Pick exactly ONE label:\n"
    " - rejection         : 'unfortunately', 'not moving forward', 'other candidates', etc.\n"
    " - screening_request : initial reachout — phone screen, recruiter chat, short Q&A.\n"
    " - interview_invite  : invitation to interview (any round — tech, behavioral, panel, take-home).\n"
    " - offer             : offer letter or offer-stage discussion.\n"
    " - autoreply         : 'we received your application', 'thanks for applying', 'will review', "
    "                       confirmation emails, automated do-not-reply systems.\n"
    " - other             : newsletter, networking, legal CCPA notice, unrelated. Default if unsure.\n"
    "\n"
    "Return strictly the JSON schema. No preamble or commentary."
)

# Deterministic pre-filters — skip the LLM when sender/subject obviously matches.
# Allow either '-' or '_' between word parts of donotreply etc. so both
# 'donotreply@x.com' and 'DO_NOT_REPLY@x.com' match.
_AUTOREPLY_FROM_PATTERNS = re.compile(
    r"(no[-_]?reply|do[-_]?not[-_]?reply|notifications?|mailer-daemon)@",
    re.IGNORECASE,
)
_AUTOREPLY_SUBJECT_PATTERNS = re.compile(
    r"(application (received|submitted|under review)|thanks? for (applying|your application)|"
    r"we (have )?received your application|your application to)",
    re.IGNORECASE,
)
_OBVIOUS_REJECTION_PATTERNS = re.compile(
    r"(unfortunately|not moving forward|decided to (move forward|proceed) with other|"
    r"we have decided not to|we regret to inform|update on your application.*not selected|"
    r"thank you for (your )?interest.*however)",
    re.IGNORECASE,
)


@dataclass
class ClassificationResult:
    classification: str
    confidence: float
    reason: str
    source: str = "llm"                              # 'llm' | 'regex'
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_input_tokens: int = 0


def _pre_filter(*, from_addr: str, subject: str, body_text: str) -> ClassificationResult | None:
    """Return a ClassificationResult if a regex confidently matches, else None
    (caller falls back to LLM)."""
    haystack = f"{subject}\n{body_text[:500]}"

    if _AUTOREPLY_FROM_PATTERNS.search(from_addr or ""):
        return ClassificationResult(
            classification="autoreply", confidence=0.95, source="regex",
            reason=f"sender matches noreply pattern: {from_addr[:60]}",
        )
    if _AUTOREPLY_SUBJECT_PATTERNS.search(subject or ""):
        return ClassificationResult(
            classification="autoreply", confidence=0.85, source="regex",
            reason=f"subject matches autoreply pattern",
        )
    if _OBVIOUS_REJECTION_PATTERNS.search(haystack):
        return ClassificationResult(
            classification="rejection", confidence=0.85, source="regex",
            reason="body contains 'unfortunately' / 'not moving forward' pattern",
        )
    return None


async def classify_email(
    client: AsyncOpenAI,
    *,
    from_addr: str,
    subject: str,
    body_text: str,
    model: str = CLASSIFIER_MODEL,
) -> ClassificationResult:
    """Run the full classifier. Tries the deterministic pre-filter first; falls
    back to LLM if nothing matches."""
    pre = _pre_filter(from_addr=from_addr, subject=subject, body_text=body_text)
    if pre is not None:
        log.info("classifier.prefilter_hit",
                  classification=pre.classification, reason=pre.reason)
        return pre

    # Trim body for the prompt (we don't need >3k chars for classification)
    snippet = (body_text or "").strip()
    if len(snippet) > 3000:
        snippet = snippet[:3000] + " ... [truncated]"

    user_msg = (
        f"From:    {from_addr}\n"
        f"Subject: {subject}\n\n"
        f"Body:\n{snippet}\n"
    )

    await get_openai_throttle().acquire()

    try:
        resp = await client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_msg},
            ],
            response_format={"type": "json_schema", "json_schema": CLASSIFIER_SCHEMA},
            temperature=0.0,
            max_tokens=CLASSIFIER_MAX_TOKENS,
        )
    except Exception as e:                              # noqa: BLE001
        log.error("classifier.api_error", error=str(e))
        return ClassificationResult(
            classification="other", confidence=0.0, source="llm",
            reason=f"api_error: {e}",
        )

    msg = resp.choices[0].message
    try:
        payload = json.loads(msg.content or "{}")
    except json.JSONDecodeError as e:
        log.warning("classifier.json_decode_failed", error=str(e), preview=(msg.content or "")[:200])
        return ClassificationResult(
            classification="other", confidence=0.0, source="llm",
            reason=f"json_decode: {e}",
        )

    usage = resp.usage
    cached = 0
    if usage and getattr(usage, "prompt_tokens_details", None):
        cached = int(getattr(usage.prompt_tokens_details, "cached_tokens", 0) or 0)

    return ClassificationResult(
        classification=payload.get("classification", "other"),
        confidence=float(payload.get("confidence", 0.0)),
        reason=payload.get("reason", ""),
        source="llm",
        prompt_tokens=int(usage.prompt_tokens) if usage else 0,
        completion_tokens=int(usage.completion_tokens) if usage else 0,
        cached_input_tokens=cached,
    )
