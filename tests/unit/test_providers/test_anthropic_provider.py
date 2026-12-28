"""Unit tests for AnthropicProvider.

All tests mock the AsyncAnthropic client — no real API calls are made.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

pytest.importorskip("anthropic", reason="anthropic SDK not installed")

from anthropic.types import TextBlock, ThinkingBlock, ToolUseBlock

from repowise.core.providers.llm.anthropic import AnthropicProvider, _to_anthropic_messages
from repowise.core.providers.llm.base import GeneratedResponse, ProviderError, RateLimitError
from repowise.core.providers.llm.specs import PROVIDER_SPECS

# ---------------------------------------------------------------------------
# Construction
# ---------------------------------------------------------------------------


def test_provider_name():
    p = AnthropicProvider(api_key="sk-ant-test")
    assert p.provider_name == "anthropic"


def test_default_model():
    p = AnthropicProvider(api_key="sk-ant-test")
    assert p.model_name == "claude-haiku-5-5"


def test_api_key_from_env(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-env")
    p = AnthropicProvider()
    assert p.provider_name == "anthropic"


def test_missing_api_key_raises(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(ProviderError):
        AnthropicProvider()


def test_opus_model():
    p = AnthropicProvider(api_key="sk-ant-test", model="claude-opus-4-6")
    assert p.model_name == "claude-opus-4-6"


def test_haiku_model():
    p = AnthropicProvider(api_key="sk-ant-test", model="claude-haiku-4-5")
    assert p.model_name == "claude-haiku-4-5"


def test_available_model_options_uses_models_endpoint(monkeypatch):
    class FakeResponse:
        def raise_for_status(self) -> None:
            pass

        def json(self) -> dict:
            return {
                "data": [
                    {
                        "id": "claude-sonnet-4-6",
                        "display_name": "Claude Sonnet 4.6",
                    },
                    {"id": "claude-haiku-5-5"},
                ]
            }

    captured: dict[str, object] = {}

    def fake_get(url, *, headers, params, timeout):
        captured["url"] = url
        captured["headers"] = headers
        captured["timeout"] = timeout
        return FakeResponse()

    monkeypatch.setattr("httpx.get", fake_get)

    options = AnthropicProvider(api_key="sk-ant-test").available_model_options()

    assert captured["url"] == "https://api.anthropic.com/v1/models"
    assert captured["headers"]["x-api-key"] == "sk-ant-test"
    assert captured["headers"]["anthropic-version"] == "2023-06-01"
    sonnet = next(option for option in options if option.model == "claude-sonnet-4-6")
    assert sonnet.label == "Claude Sonnet 4.6"
    assert sonnet.reasoning_modes == ("auto",)
    assert sonnet.recommended is False
    # The default model is the one flagged as recommended.
    haiku = next(option for option in options if option.model == "claude-haiku-5-5")
    assert haiku.recommended is True


# ---------------------------------------------------------------------------
# Successful generation
# ---------------------------------------------------------------------------


def _make_mock_response(
    text: str = "# Doc\nContent.",
    *,
    stop_reason: str = "end_turn",
) -> MagicMock:
    usage = MagicMock()
    usage.input_tokens = 200
    usage.output_tokens = 80
    usage.cache_read_input_tokens = 50
    usage.cache_creation_input_tokens = 30

    content_block = MagicMock()
    content_block.text = text

    response = MagicMock()
    response.content = [content_block]
    response.usage = usage
    response.stop_reason = stop_reason
    return response


async def test_generate_returns_generated_response():
    provider = AnthropicProvider(api_key="sk-ant-test")
    mock_response = _make_mock_response("Hello from Claude")

    with patch("anthropic.AsyncAnthropic") as mock_client:
        mock_client.return_value.messages.create = AsyncMock(return_value=mock_response)
        provider._client = mock_client.return_value
        result = await provider.generate("sys", "user")

    assert isinstance(result, GeneratedResponse)
    assert result.content == "Hello from Claude"
    assert result.stop_reason == "end_turn"
    assert result.provider_stop_reason == "end_turn"


async def test_generate_preserves_max_tokens_stop_reason():
    provider = AnthropicProvider(api_key="sk-ant-test")
    mock_response = _make_mock_response(stop_reason="max_tokens")

    with patch("anthropic.AsyncAnthropic") as mock_client:
        mock_client.return_value.messages.create = AsyncMock(return_value=mock_response)
        provider._client = mock_client.return_value
        result = await provider.generate("sys", "user")

    assert result.stop_reason == "max_tokens"
    assert result.provider_stop_reason == "max_tokens"


async def test_generate_token_counts_with_cache():
    provider = AnthropicProvider(api_key="sk-ant-test")
    mock_response = _make_mock_response()

    with patch("anthropic.AsyncAnthropic") as mock_client:
        mock_client.return_value.messages.create = AsyncMock(return_value=mock_response)
        provider._client = mock_client.return_value
        result = await provider.generate("sys", "user")

    assert result.input_tokens == 280
    assert result.output_tokens == 80
    assert result.cached_tokens == 50
    assert result.usage["input_tokens"] == 280
    assert result.usage["cache_creation_input_tokens"] == 30
    assert result.usage["cache_read_input_tokens"] == 50


async def test_generate_sends_correct_params():
    provider = AnthropicProvider(api_key="sk-ant-test", model="claude-haiku-4-5")
    mock_response = _make_mock_response()
    captured_kwargs: list[dict] = []

    async def fake_create(**kwargs):
        captured_kwargs.append(kwargs)
        return mock_response

    with patch("anthropic.AsyncAnthropic") as mock_client:
        mock_client.return_value.messages.create = fake_create
        provider._client = mock_client.return_value
        await provider.generate("system msg", "user msg", max_tokens=1024, temperature=0.1)

    kw = captured_kwargs[0]
    assert kw["model"] == "claude-haiku-4-5"
    assert kw["max_tokens"] == 1024
    assert kw["temperature"] == 0.1
    assert kw["system"] == "system msg"
    assert kw["messages"] == [{"role": "user", "content": "user msg"}]


async def test_generate_omits_temperature_for_haiku_5_5():
    """Haiku 5.5 returns a 400 for any non-default sampling parameter."""
    provider = AnthropicProvider(api_key="sk-ant-test", model="claude-haiku-5-5")
    create = AsyncMock(return_value=_make_mock_response())

    with patch("anthropic.AsyncAnthropic") as mock_client:
        mock_client.return_value.messages.create = create
        provider._client = mock_client.return_value
        await provider.generate("system msg", "user msg", temperature=0.1)

    assert "temperature" not in create.call_args.kwargs


async def test_generate_skips_thinking_block_before_text():
    provider = AnthropicProvider(api_key="sk-ant-test")
    mock_response = _make_mock_response()
    mock_response.content = [
        ThinkingBlock(
            type="thinking",
            thinking="Internal reasoning",
            signature="test-signature",
        ),
        TextBlock(
            type="text",
            text="Hello after thinking",
        ),
    ]

    with patch("anthropic.AsyncAnthropic") as mock_client:
        mock_client.return_value.messages.create = AsyncMock(return_value=mock_response)
        provider._client = mock_client.return_value
        result = await provider.generate("sys", "user")

    assert result.content == "Hello after thinking"


# ---------------------------------------------------------------------------
# Error mapping
# ---------------------------------------------------------------------------


async def test_rate_limit_error():
    from anthropic import RateLimitError as _AnthropicRateLimitError

    provider = AnthropicProvider(api_key="sk-ant-test")

    with patch("anthropic.AsyncAnthropic") as mock_client:
        mock_client.return_value.messages.create = AsyncMock(
            side_effect=_AnthropicRateLimitError.__new__(_AnthropicRateLimitError)
        )
        provider._client = mock_client.return_value
        with pytest.raises(RateLimitError):
            await provider.generate("sys", "user")


async def test_api_status_error():
    from anthropic import APIStatusError as _AnthropicAPIStatusError

    provider = AnthropicProvider(api_key="sk-ant-test")

    err = _AnthropicAPIStatusError.__new__(_AnthropicAPIStatusError)
    err.status_code = 500

    with patch("anthropic.AsyncAnthropic") as mock_client:
        mock_client.return_value.messages.create = AsyncMock(side_effect=err)
        provider._client = mock_client.return_value
        with pytest.raises(ProviderError):
            await provider.generate("sys", "user")


# ---------------------------------------------------------------------------
# Chat: thinking blocks survive the tool loop
# ---------------------------------------------------------------------------


def _finished_stream(content: list) -> MagicMock:
    """A stream with no events left, only the accumulated final message."""
    stream = MagicMock()
    stream.__aenter__.return_value = stream
    stream.__aiter__.return_value = []
    stream.get_final_message = AsyncMock(return_value=MagicMock(content=content))
    return stream


async def _stream_events(content: list) -> list:
    provider = AnthropicProvider(api_key="sk-ant-test", model="claude-haiku-5-5")
    provider._client = MagicMock()
    provider._client.messages.stream = MagicMock(return_value=_finished_stream(content))
    return [e async for e in provider.stream_chat([], [], "sys")]


async def test_stream_chat_emits_turn_content_when_it_thought():
    events = await _stream_events(
        [
            ThinkingBlock(type="thinking", thinking="", signature="sig"),
            ToolUseBlock(type="tool_use", id="t1", name="get_risk", input={"a": 1}),
        ]
    )

    assert [e.type for e in events] == ["assistant_content"]
    assert events[0].content_blocks == [
        {"type": "thinking", "thinking": "", "signature": "sig"},
        {"type": "tool_use", "id": "t1", "name": "get_risk", "input": {"a": 1}},
    ]


async def test_stream_chat_emits_nothing_extra_without_thinking():
    events = await _stream_events([TextBlock(type="text", text="hi")])

    assert events == []


def test_assistant_provider_content_is_replayed_verbatim():
    blocks = [
        {"type": "thinking", "thinking": "", "signature": "sig"},
        {"type": "text", "text": "Checking."},
        {"type": "tool_use", "id": "t1", "name": "get_risk", "input": {"a": 1}},
    ]
    message = {
        "role": "assistant",
        "content": "Checking.",
        "tool_calls": [
            {"id": "t1", "type": "function", "function": {"name": "get_risk", "arguments": "{}"}}
        ],
        "provider_content": blocks,
    }

    assert _to_anthropic_messages([message]) == [{"role": "assistant", "content": blocks}]


async def test_stream_chat_ends_with_the_calls_usage():
    provider = AnthropicProvider(api_key="sk-ant-test", model="claude-haiku-5-5")
    stream = _finished_stream([TextBlock(type="text", text="hi")])
    usage = MagicMock(
        input_tokens=200, output_tokens=80, cache_read_input_tokens=50, cache_creation_input_tokens=None
    )
    stream.get_final_message = AsyncMock(return_value=MagicMock(content=[], usage=usage))
    provider._client = MagicMock()
    provider._client.messages.stream = MagicMock(return_value=stream)

    events = [e async for e in provider.stream_chat([], [], "sys")]

    assert [(e.type, e.input_tokens, e.output_tokens) for e in events] == [("usage", 250, 80)]


@pytest.mark.parametrize("model", PROVIDER_SPECS["anthropic"].models)
async def test_requests_carry_nothing_the_listed_models_reject(model):
    """They answer 400 to sampling parameters, thinking settings and a forced tool."""
    provider = AnthropicProvider(api_key="sk-ant-test", model=model)
    provider._client = MagicMock()
    provider._client.messages.stream = MagicMock(return_value=_finished_stream([]))
    usage = MagicMock(input_tokens=1, output_tokens=1, cache_read_input_tokens=0, cache_creation_input_tokens=0)
    reply = MagicMock(content=[TextBlock(type="text", text="hi")], usage=usage, stop_reason="end_turn")
    provider._client.messages.create = AsyncMock(return_value=reply)

    tool = {"type": "function", "function": {"name": "t", "parameters": {"type": "object"}}}
    [e async for e in provider.stream_chat([], [tool], "sys")]
    await provider.generate("sys", "user")

    allowed = {"model", "max_tokens", "system", "messages"}
    assert set(provider._client.messages.stream.call_args.kwargs) == allowed | {"tools"}
    assert set(provider._client.messages.create.call_args.kwargs) == allowed


async def test_stream_chat_marks_the_system_prompt_cacheable():
    provider = AnthropicProvider(api_key="sk-ant-test", model="claude-haiku-5-5")
    provider._client = MagicMock()
    provider._client.messages.stream = MagicMock(return_value=_finished_stream([]))

    [e async for e in provider.stream_chat([], [], "sys")]

    assert provider._client.messages.stream.call_args.kwargs["system"] == [
        {"type": "text", "text": "sys", "cache_control": {"type": "ephemeral"}}
    ]


# ---------------------------------------------------------------------------
# Effort
# ---------------------------------------------------------------------------


@pytest.fixture
def _models_api(monkeypatch):
    """A Models API with one effort model and one without; counts the reads."""
    from repowise.core.providers.llm import anthropic as module

    monkeypatch.setattr(module, "_ANTHROPIC_EFFORTS_BY_BASE", {})
    reads: list[str] = []
    on, off = {"supported": True}, {"supported": False}

    class FakeResponse:
        def raise_for_status(self) -> None:
            pass

        def json(self) -> dict:
            effort = {"supported": True, "low": on, "medium": on, "high": on, "xhigh": off}
            return {
                "data": [
                    {"id": "claude-opus-4-6", "capabilities": {"effort": effort}},
                    {"id": "claude-haiku-4-5", "capabilities": {"effort": {"supported": False}}},
                    {"id": "claude-opus-4-5-20251101", "capabilities": {"effort": effort}},
                    {"id": "claude-old", "capabilities": None},
                ]
            }

    def fake_get(url, **_kw):
        reads.append(url)
        return FakeResponse()

    monkeypatch.setattr("httpx.get", fake_get)
    return reads


def test_model_options_list_each_models_efforts(_models_api):
    options = AnthropicProvider(api_key="k").available_model_options()

    assert {o.model: o.reasoning_modes for o in options} == {
        "claude-opus-4-6": ("auto", "low", "medium", "high"),
        "claude-haiku-4-5": ("auto",),
        "claude-opus-4-5-20251101": ("auto", "low", "medium", "high"),
        "claude-old": ("auto",),
    }


async def _generate(model: str, reasoning: str, times: int = 1) -> AsyncMock:
    provider = AnthropicProvider(api_key="k", model=model)
    create = AsyncMock(return_value=_make_mock_response())
    provider._client = MagicMock()
    provider._client.messages.create = create
    for _ in range(times):
        await provider.generate("sys", "user", reasoning=reasoning)
    return create


async def test_generate_sends_a_supported_effort_and_lists_models_once(_models_api):
    create = await _generate("claude-opus-4-6", "high", times=2)

    assert create.call_args.kwargs["extra_body"] == {"output_config": {"effort": "high"}}
    assert len(_models_api) == 1


async def test_the_short_name_of_a_dated_model_takes_its_efforts(_models_api):
    create = await _generate("claude-opus-4-5", "low")

    assert create.call_args.kwargs["extra_body"] == {"output_config": {"effort": "low"}}


async def test_auto_sends_no_effort_and_lists_no_models(_models_api):
    create = await _generate("claude-opus-4-6", "auto")

    assert "extra_body" not in create.call_args.kwargs
    assert _models_api == []


@pytest.mark.parametrize(
    ("model", "reasoning"),
    [("claude-opus-4-6", "xhigh"), ("claude-haiku-4-5", "low"), ("claude-unlisted", "low")],
)
async def test_an_effort_the_model_lacks_fails_before_the_call(_models_api, model, reasoning):
    with pytest.raises(ProviderError, match=f"reasoning='{reasoning}' is not supported"):
        await _generate(model, reasoning)


def test_short_prose_sends_no_effort_before_or_after_a_listing(_models_api):
    from repowise.core.providers.llm.base import light_reasoning

    provider = AnthropicProvider(api_key="k", model="claude-opus-4-6")
    before = light_reasoning(provider)
    provider.available_model_options()

    assert "low" in provider.supported_reasoning_modes()
    assert (before, light_reasoning(provider)) == ("auto", "auto")


async def test_an_unread_model_list_is_named_in_the_refusal(_models_api, monkeypatch):
    def down(_url, **_kw):
        raise OSError("timed out")

    monkeypatch.setattr("httpx.get", down)

    with pytest.raises(ProviderError, match="could not be read"):
        await _generate("claude-opus-4-6", "high")
