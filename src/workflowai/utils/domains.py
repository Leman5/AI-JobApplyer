"""Company-name -> likely email-domain heuristics + ATS-host allowlist.

Used by the response classifier to decide whether an incoming email could plausibly
be from a company we've applied to. Emails from unknown domains skip the LLM
classifier entirely and get tagged as 'other' deterministically — cuts false
positives + saves token cost.

The mapping is heuristic-only: company "Anthropic, PBC." -> {anthropic.com,
anthropicpbc.com}. We don't validate that the domain actually exists. Recruiter
emails often come via ATS hosts (Greenhouse, Lever, etc.), so those are
allowlisted regardless of company.
"""

from __future__ import annotations

import re

# Standard ATS / recruiting-platform domains. Mail from these is almost always
# job-related — keep them on a permanent allowlist regardless of which company.
ATS_DOMAIN_ALLOWLIST: frozenset[str] = frozenset({
    "greenhouse.io",
    "boards.greenhouse.io",
    "boards-mail.greenhouse.io",
    "hire.lever.co",
    "lever.co",
    "ashbyhq.com",
    "myworkdayjobs.com",
    "workday.com",
    "wd1.myworkdayjobs.com",
    "wd2.myworkdayjobs.com",
    "wd3.myworkdayjobs.com",
    "wd5.myworkdayjobs.com",
    "smartrecruiters.com",
    "workable.com",
    "apply.workable.com",
    "recruitee.com",
    "icims.com",
    "successfactors.com",
    "taleo.net",
    "eightfold.ai",
    "personio.com",
    "rippling.com",
    "wellfound.com",
    "linkedin.com",          # InMail from LinkedIn recruiter inbox
    "messaging.linkedin.com",
    "seek.com.au",
})

# Common corporate-suffix words to strip when guessing a domain from a name.
_SUFFIX_WORDS = re.compile(
    r"\b(inc|incorporated|llc|ltd|limited|gmbh|pbc|corp|corporation|company|co|"
    r"the|and|labs?|ai|ml|technologies|tech|systems?)\b",
    re.IGNORECASE,
)
_NON_ALNUM = re.compile(r"[^a-z0-9]")


def _strip_to_slug(name: str) -> str:
    """Strip a company display name to a lowercase, alphanumeric-only slug.
    'Anthropic, PBC.' -> 'anthropic'
    'Tata Consultancy Services' -> 'tataconsultancyservices'
    """
    s = name.lower()
    s = _SUFFIX_WORDS.sub("", s)
    s = _NON_ALNUM.sub("", s)
    return s


def candidate_domains_for_company(name: str) -> set[str]:
    """Best-effort: convert a company display name into the set of likely
    primary email domains. Always includes at least the slug+.com guess.

    Conservative on purpose: false positives here are fine (we then call the
    LLM and let it decide), but false negatives skip the LLM and might lose
    real recruiter mail. So we emit a few variants per name.
    """
    if not name:
        return set()
    slug = _strip_to_slug(name)
    if not slug or len(slug) < 2:
        return set()

    domains = {f"{slug}.com"}
    # Some companies use .io / .ai / .co domains — emit guesses for short slugs.
    if len(slug) <= 12:
        domains.add(f"{slug}.io")
        domains.add(f"{slug}.ai")
        domains.add(f"{slug}.co")
    # Multi-word originals: also try concatenated word boundaries.
    if " " in name.lower():
        first_word = name.lower().split()[0]
        fw_slug = _NON_ALNUM.sub("", first_word)
        if fw_slug and len(fw_slug) > 2:
            domains.add(f"{fw_slug}.com")
    return domains


def extract_domain(email_address: str) -> str | None:
    """Pull just the domain part from an RFC-822-ish From line.
    Handles: 'Recruiter Name <name@company.com>', 'name@company.com', etc.
    Returns lowercase domain or None if unparseable.
    """
    if not email_address:
        return None
    # Take everything between < and > if present
    m = re.search(r"<([^>]+)>", email_address)
    addr = m.group(1) if m else email_address.strip()
    if "@" not in addr:
        return None
    return addr.rsplit("@", 1)[-1].strip().lower()


def is_potentially_job_related(
    from_addr: str,
    applied_company_names: list[str] | set[str],
) -> bool:
    """Returns True if the email's sender domain plausibly belongs to a company
    we've applied to, OR is a known ATS host. Else False -> caller can skip
    the LLM classifier.
    """
    domain = extract_domain(from_addr)
    if not domain:
        return False

    if domain in ATS_DOMAIN_ALLOWLIST:
        return True

    # Also match sub-domains of ATS hosts (e.g. boards-mail.greenhouse.io,
    # mail.eu.lever.co). We do this by checking each allowlisted root suffix.
    for allowed in ATS_DOMAIN_ALLOWLIST:
        # 'boards-mail.greenhouse.io' endswith '.greenhouse.io' or 'greenhouse.io'
        if domain.endswith("." + allowed) or domain == allowed:
            return True

    candidate_domains: set[str] = set()
    for name in applied_company_names:
        candidate_domains.update(candidate_domains_for_company(name))

    if domain in candidate_domains:
        return True
    # Also accept subdomains of candidate domains (careers.stripe.com vs stripe.com)
    for cd in candidate_domains:
        if domain.endswith("." + cd):
            return True

    return False
