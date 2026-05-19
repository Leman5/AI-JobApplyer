"""ThrottledChatOpenAI — a browser-use BaseChatModel-compatible wrapper around
AsyncOpenAI that enforces the project-wide 20s call gap via the global throttle.

browser-use ships ChatVercel / ChatAWS / ChatGoogle / ChatMistral, but no direct
ChatOpenAI. This adapter fills that gap AND ensures every LLM call the form-filler
makes goes through the same throttle as the scorer (memory rule from 2026-05-11).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, TypeVar

import structlog
from openai import AsyncOpenAI

from browser_use.llm.base import BaseChatModel
from browser_use.llm.messages import (
    AssistantMessage,
    BaseMessage,
    ContentPartImageParam,
    ContentPartTextParam,
    SystemMessage,
    UserMessage,
)
from browser_use.llm.views import ChatInvokeCompletion, ChatInvokeUsage

from workflowai.utils.throttle import get_openai_throttle

log = structlog.get_logger(__name__)

T = TypeVar("T")


def _content_to_openai(content: str | list[Any]) -> str | list[dict[str, Any]]:
    """Convert browser-use content (string OR list of ContentPart*Param) to the
    OpenAI Chat Completions content format."""
    if isinstance(content, str):
        return content

    parts: list[dict[str, Any]] = []
    for c in content:
        if isinstance(c, ContentPartTextParam) or (hasattr(c, "type") and c.type == "text"):
            parts.append({"type": "text", "text": c.text})
        elif isinstance(c, ContentPartImageParam) or (hasattr(c, "type") and c.type == "image_url"):
            # browser-use stores it as image_url already; preserve detail level if present
            img = getattr(c, "image_url", None)
            if img is None:
                continue
            url = img.url if hasattr(img, "url") else img.get("url")
            detail = (img.detail if hasattr(img, "detail") else img.get("detail")) or "auto"
            parts.append({"type": "image_url", "image_url": {"url": url, "detail": detail}})
        else:
            # Unknown content type — coerce to text repr (defensive; the planner doesn't emit refusals)
            parts.append({"type": "text", "text": str(c)})
    return parts


def _message_to_openai(msg: BaseMessage) -> dict[str, Any]:
    """Browser-use BaseMessage -> OpenAI message dict."""
    if isinstance(msg, SystemMessage):
        return {"role": "system", "content": _content_to_openai(msg.content)}
    if isinstance(msg, UserMessage):
        return {"role": "user", "content": _content_to_openai(msg.content)}
    if isinstance(msg, AssistantMessage):
        return {"role": "assistant", "content": _content_to_openai(msg.content or "")}
    # Fallback: rely on duck typing — protocol shape only requires `role` and `content`
    return {"role": getattr(msg, "role", "user"), "content": _content_to_openai(getattr(msg, "content", ""))}


def _usage_from_openai(usage: Any) -> ChatInvokeUsage | None:
    if usage is None:
        return None
    prompt_details = getattr(usage, "prompt_tokens_details", None)
    cached = (
        getattr(prompt_details, "cached_tokens", None) if prompt_details is not None else None
    )
    return ChatInvokeUsage(
        prompt_tokens=getattr(usage, "prompt_tokens", 0) or 0,
        prompt_cached_tokens=cached,
        prompt_cache_creation_tokens=None,
        prompt_image_tokens=None,
        completion_tokens=getattr(usage, "completion_tokens", 0) or 0,
        total_tokens=getattr(usage, "total_tokens", 0) or 0,
    )


@dataclass
class ThrottledChatOpenAI(BaseChatModel):
    """browser-use compatible OpenAI LLM with project-wide call throttle.

    The throttle is the same singleton the scorer uses, so scoring + form-filling
    contend for the same 20s gap. This is intentional — we want one global pace,
    not per-component.
    """

    model: str = "gpt-4o"
    api_key: str | None = None
    temperature: float = 0.0
    max_tokens: int | None = None
    timeout: float | None = 60.0
    max_retries: int = 3

    _client: AsyncOpenAI | None = field(default=None, repr=False)

    @property
    def provider(self) -> str:
        return "openai"

    @property
    def name(self) -> str:
        return self.model

    @property
    def model_name(self) -> str:
        return self.model

    def _client_get(self) -> AsyncOpenAI:
        if self._client is None:
            self._client = AsyncOpenAI(
                api_key=self.api_key,
                timeout=self.timeout,
                max_retries=self.max_retries,
            )
        return self._client

    async def ainvoke(
        self,
        messages: list[BaseMessage],
        output_format: type[T] | None = None,
        **kwargs: Any,
    ) -> ChatInvokeCompletion[T] | ChatInvokeCompletion[str]:
        """Make one LLM call, gated on the global 20s OpenAI throttle.

        - output_format=None → returns ChatInvokeCompletion[str] (raw text).
        - output_format=PydanticModel → uses OpenAI's parse helper, returns
          ChatInvokeCompletion[T] with the parsed object.
        """
        await get_openai_throttle().acquire()

        oai_messages = [_message_to_openai(m) for m in messages]
        params: dict[str, Any] = {
            "model": self.model,
            "messages": oai_messages,
            "temperature": self.temperature,
        }
        if self.max_tokens is not None:
            params["max_tokens"] = self.max_tokens

        # browser-use sometimes passes its own kwargs (session_id, etc.) that the
        # OpenAI SDK doesn't accept. Filter to known-safe ones so we don't trip on
        # API version skew. The OpenAI SDK accepts these via chat.completions.create():
        _SAFE_KWARGS = {
            "frequency_penalty", "logit_bias", "logprobs", "max_completion_tokens",
            "max_tokens", "n", "presence_penalty", "response_format", "seed",
            "stop", "stream", "stream_options", "temperature", "tool_choice",
            "tools", "top_logprobs", "top_p", "user", "service_tier",
            "parallel_tool_calls", "reasoning_effort", "metadata", "store",
        }
        for k, v in kwargs.items():
            if k in _SAFE_KWARGS:
                params[k] = v
            # else: silently drop (e.g. session_id from browser-use)

        client = self._client_get()

        if output_format is None:
            resp = await client.chat.completions.create(**params)
            text = (resp.choices[0].message.content if resp.choices else "") or ""
            return ChatInvokeCompletion(
                completion=text,
                usage=_usage_from_openai(resp.usage),
                stop_reason=(resp.choices[0].finish_reason if resp.choices else None),
            )

        # Structured Outputs (Pydantic model). OpenAI's .parse() helper handles the
        # schema, validation, and returns `message.parsed` typed correctly.
        resp = await client.chat.completions.parse(
            response_format=output_format,
            **params,
        )
        parsed = resp.choices[0].message.parsed if resp.choices else None
        return ChatInvokeCompletion(
            completion=parsed,                          # type: ignore[arg-type]
            usage=_usage_from_openai(resp.usage),
            stop_reason=(resp.choices[0].finish_reason if resp.choices else None),
        )
