"""Discovery contracts. Every source (ATS API, board, LinkedIn) yields RawJob dicts
through a JobSource ABC. The normalizer downstream turns RawJob into canonical Job
records ready for SQLite insertion.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any


@dataclass
class RawJob:
    """What a source emits — partially structured. Some fields are optional because
    not every source provides every signal. The normalizer fills in canonical values."""

    source: str                                    # 'greenhouse' | 'lever' | 'ashby' | ... | 'linkedin-browser'
    source_job_id: str                             # provider's stable ID
    company_name: str
    title: str
    apply_url: str
    description: str = ""                          # plain text preferred
    description_html: str = ""
    location_text: str = ""                        # raw, unparsed
    country: str | None = None                     # ISO-2 if known
    remote: bool | None = None
    employment_type: str | None = None
    salary_min: int | None = None
    salary_max: int | None = None
    salary_currency: str | None = None
    posted_at: str | None = None                   # ISO datetime if known
    easy_apply_only: bool = False                  # LinkedIn-specific
    raw: dict[str, Any] = field(default_factory=dict)


class JobSource(ABC):
    """Async iterable of RawJob. Adapters implement fetch()."""

    name: str                                      # e.g. 'greenhouse:anthropic'

    @abstractmethod
    async def fetch(self) -> AsyncIterator[RawJob]:
        """Yield RawJob items. Adapters should handle their own pagination + retries
        (via utils.http.get_with_retry). Errors that prevent ANY yield should raise;
        partial failures should log and continue."""
        # The body intentionally raises NotImplementedError + yields nothing — concrete
        # subclasses override. The `yield` keyword is only needed in subclasses to make
        # them async generators.
        raise NotImplementedError
        if False:                                  # pragma: no cover — type-hint trick
            yield
