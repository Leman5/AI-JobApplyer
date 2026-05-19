"""HTTP client with retry/backoff and a polite user agent.

Discovery adapters call `get_async_client()` once and reuse it. The semaphore
caps concurrency so we don't hammer ATS APIs.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import Any

import httpx
from tenacity import (
    AsyncRetrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

USER_AGENT = "workflowAI/0.1 (+https://github.com/local; job-application-agent)"
DEFAULT_TIMEOUT = httpx.Timeout(30.0, connect=10.0)
DEFAULT_LIMITS = httpx.Limits(max_connections=10, max_keepalive_connections=5)

_concurrency_sem = asyncio.Semaphore(4)


@asynccontextmanager
async def get_async_client(**overrides: Any):
    """Async context manager yielding an httpx.AsyncClient with sane defaults."""
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json, text/html;q=0.9"}
    headers.update(overrides.pop("headers", {}))
    async with httpx.AsyncClient(
        headers=headers,
        timeout=overrides.pop("timeout", DEFAULT_TIMEOUT),
        limits=overrides.pop("limits", DEFAULT_LIMITS),
        follow_redirects=overrides.pop("follow_redirects", True),
        **overrides,
    ) as client:
        yield client


_RETRY_EXCEPTIONS = (httpx.TransportError, httpx.HTTPStatusError, httpx.ReadTimeout)


async def get_with_retry(
    client: httpx.AsyncClient,
    url: str,
    *,
    retry_on_status: tuple[int, ...] = (429, 500, 502, 503, 504),
    max_attempts: int = 3,
    **kwargs: Any,
) -> httpx.Response:
    """GET with exponential backoff on transport errors and listed HTTP statuses.

    Honors the global concurrency semaphore so multiple adapters don't stampede.
    """
    async for attempt in AsyncRetrying(
        stop=stop_after_attempt(max_attempts),
        wait=wait_exponential(multiplier=1, min=1, max=8),
        retry=retry_if_exception_type(_RETRY_EXCEPTIONS),
        reraise=True,
    ):
        with attempt:
            async with _concurrency_sem:
                resp = await client.get(url, **kwargs)
                if resp.status_code in retry_on_status:
                    raise httpx.HTTPStatusError(
                        f"retryable status {resp.status_code}",
                        request=resp.request,
                        response=resp,
                    )
            return resp
    raise RuntimeError("unreachable")  # pragma: no cover
