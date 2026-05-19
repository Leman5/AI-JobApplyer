"""Tests for the ThrottledChatOpenAI adapter — verify it implements browser-use's
BaseChatModel protocol correctly, applies the throttle, and translates message
shapes."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from browser_use.llm.messages import AssistantMessage, SystemMessage, UserMessage

from workflowai.apply.llm import (
    ThrottledChatOpenAI,
    _content_to_openai,
    _message_to_openai,
    _usage_from_openai,
)


# ─── message conversion ──────────────────────────────────────────────────
def test_convert_string_content_passes_through():
    out = _content_to_openai("hello world")
    assert out == "hello world"


def test_convert_system_message():
    msg = SystemMessage(content="You are an agent.")
    out = _message_to_openai(msg)
    assert out["role"] == "system"
    assert out["content"] == "You are an agent."


def test_convert_user_message():
    msg = UserMessage(content="Click the apply button.")
    out = _message_to_openai(msg)
    assert out["role"] == "user"
    assert out["content"] == "Click the apply button."


def test_convert_assistant_message_with_none_content():
    msg = AssistantMessage(content=None)
    out = _message_to_openai(msg)
    assert out["role"] == "assistant"
    assert out["content"] == ""


# ─── usage extraction ────────────────────────────────────────────────────
def test_usage_extracts_cached_tokens():
    usage = SimpleNamespace(
        prompt_tokens=1500,
        completion_tokens=200,
        total_tokens=1700,
        prompt_tokens_details=SimpleNamespace(cached_tokens=1200),
    )
    out = _usage_from_openai(usage)
    assert out.prompt_tokens == 1500
    assert out.completion_tokens == 200
    assert out.prompt_cached_tokens == 1200


def test_usage_handles_none_usage():
    assert _usage_from_openai(None) is None


# ─── ThrottledChatOpenAI ─────────────────────────────────────────────────
def test_provider_name_model_attrs():
    llm = ThrottledChatOpenAI(model="gpt-4o", api_key="sk-test")
    assert llm.provider == "openai"
    assert llm.name == "gpt-4o"
    assert llm.model_name == "gpt-4o"


@pytest.mark.asyncio
async def test_ainvoke_no_output_format(monkeypatch):
    """ainvoke with no output_format → returns ChatInvokeCompletion[str]."""
    llm = ThrottledChatOpenAI(model="gpt-4o", api_key="sk-test")

    # Mock the underlying AsyncOpenAI client
    mock_response = SimpleNamespace(
        choices=[SimpleNamespace(
            message=SimpleNamespace(content="here is the next action"),
            finish_reason="stop",
        )],
        usage=SimpleNamespace(
            prompt_tokens=500, completion_tokens=80, total_tokens=580,
            prompt_tokens_details=SimpleNamespace(cached_tokens=400),
        ),
    )
    fake_client = MagicMock()
    fake_client.chat = MagicMock()
    fake_client.chat.completions = MagicMock()
    fake_client.chat.completions.create = AsyncMock(return_value=mock_response)
    llm._client = fake_client

    messages = [SystemMessage(content="You are an agent."),
                UserMessage(content="What's next?")]
    out = await llm.ainvoke(messages)

    assert out.completion == "here is the next action"
    assert out.usage.prompt_tokens == 500
    assert out.usage.prompt_cached_tokens == 400
    assert out.stop_reason == "stop"

    # Verify the call was constructed correctly
    call_kwargs = fake_client.chat.completions.create.call_args.kwargs
    assert call_kwargs["model"] == "gpt-4o"
    assert call_kwargs["temperature"] == 0.0
    assert len(call_kwargs["messages"]) == 2
    assert call_kwargs["messages"][0]["role"] == "system"
    assert call_kwargs["messages"][1]["role"] == "user"


@pytest.mark.asyncio
async def test_ainvoke_uses_throttle(monkeypatch):
    """Verify get_openai_throttle().acquire() is awaited before each call.

    The conftest autouse `_fast_openai_throttle` patches the throttle to a
    no-op `_NoopThrottle`. We replace it here with a counter so we can assert
    the acquire happened exactly once per ainvoke call.
    """
    from workflowai.apply import llm as llm_mod

    acquire_calls = []

    class CountingThrottle:
        async def acquire(self):
            acquire_calls.append(1)

    monkeypatch.setattr(llm_mod, "get_openai_throttle", lambda: CountingThrottle())

    llm = ThrottledChatOpenAI(model="gpt-4o", api_key="sk-test")
    fake_client = MagicMock()
    fake_client.chat = MagicMock()
    fake_client.chat.completions = MagicMock()
    fake_client.chat.completions.create = AsyncMock(return_value=SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="ok"),
                                  finish_reason="stop")],
        usage=None,
    ))
    llm._client = fake_client

    await llm.ainvoke([UserMessage(content="hi")])
    await llm.ainvoke([UserMessage(content="hello")])

    assert len(acquire_calls) == 2
