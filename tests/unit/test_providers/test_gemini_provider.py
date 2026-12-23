"""Unit tests for GeminiProvider.

All tests mock google.genai.Client — no real API calls are made.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

pytest.importorskip("google.genai", reason="google-genai SDK not installed")
from google.genai import types as genai_types

from repowise.core.providers.llm import gemini as gemini_module
from repowise.core.providers.llm.base import GeneratedResponse, ProviderError, RateLimitError
from repowise.core.providers.llm.gemini import GeminiProvider

# ---------------------------------------------------------------------------
# Construction
# ---------------------------------------------------------------------------


def test_missing_api_key_raises_provider_error(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    with pytest.raises(ProviderError, match="No API key found"):
        GeminiProvider(api_key=None)


def test_api_key_from_env(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    p = GeminiProvider()
    assert p.provider_name == "gemini"


def test_google_api_key_fallback(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("GOOGLE_API_KEY", "google-key")
    p = GeminiProvider()
    assert p._api_key == "google-key"


def test_provider_name():
    p = GeminiProvider(api_key="k")
    assert p.provider_name == "gemini"


def test_model_name_default():
    p = GeminiProvider(api_key="k")
    assert p.model_name == "gemini-3.5-flash-lite"


def test_model_name_custom():
    p = GeminiProvider(model="gemini-3-flash-preview", api_key="k")
    assert p.model_name == "gemini-3-flash-preview"


def test_available_model_options_lists_generate_content_models(monkeypatch):
    class FakeResponse:
        def __init__(self, payload: dict) -> None:
            self._payload = payload

        def raise_for_status(self) -> None:
            pass

        def json(self) -> dict:
            return self._payload

    calls: list[dict[str, object]] = []

    def fake_get(url, *, headers, params, timeout):
        calls.append(
            {
                "url": url,
                "headers": headers,
                "params": params,
                "timeout": timeout,
            }
        )
        return FakeResponse(
            {
                "models": [
                    {
                        "name": "models/gemini-3.5-flash-lite",
                        "displayName": "Gemini Flash Lite",
                        "supportedGenerationMethods": ["generateContent"],
                        "thinking": True,
                    },
                    {
                        "name": "models/gemini-embed",
                        "supportedGenerationMethods": ["embedContent"],
                    },
                ]
            }
        )

    monkeypatch.setattr("httpx.get", fake_get)

    options = GeminiProvider(api_key="k").available_model_options()

    assert calls[0]["url"] == "https://generativelanguage.googleapis.com/v1beta/models"
    assert calls[0]["headers"] == {"x-goog-api-key": "k"}
    models = [option.model for option in options]
    assert "gemini-3.5-flash-lite" in models
    assert "gemini-embed" not in models
    option = next(option for option in options if option.model == "gemini-3.5-flash-lite")
    assert option.label == "Gemini Flash Lite"
    assert option.reasoning_modes == ("auto", "minimal", "low", "medium", "high")
    assert GeminiProvider(api_key="k").supported_reasoning_modes() == (
        "auto",
        "minimal",
        "low",
        "medium",
        "high",
    )


# ---------------------------------------------------------------------------
# Successful generation
# ---------------------------------------------------------------------------


def _make_mock_response(
    text: str = "# Doc\nContent here.",
    *,
    finish_reason=None,
) -> MagicMock:
    usage = MagicMock()
    usage.prompt_token_count = 100
    usage.candidates_token_count = 50
    usage.cached_content_token_count = 0
    usage.thoughts_token_count = 0
    usage.total_token_count = 150

    response = MagicMock()
    response.text = text
    response.usage_metadata = usage
    candidate = MagicMock()
    candidate.finish_reason = finish_reason or genai_types.FinishReason.STOP
    response.candidates = [candidate]
    return response


async def test_generate_returns_generated_response():
    provider = GeminiProvider(api_key="fake-key")
    mock_response = _make_mock_response("Hello world")

    with patch("google.genai.Client") as mock_client:
        mock_client.return_value.models.generate_content.return_value = mock_response
        result = await provider.generate("sys", "user")

    assert isinstance(result, GeneratedResponse)
    assert result.content == "Hello world"
    assert result.stop_reason == "end_turn"
    assert result.provider_stop_reason == "STOP"


async def test_generate_maps_max_tokens_finish_reason():
    provider = GeminiProvider(api_key="fake-key")
    mock_response = _make_mock_response(finish_reason=genai_types.FinishReason.MAX_TOKENS)

    with patch("google.genai.Client") as mock_client:
        mock_client.return_value.models.generate_content.return_value = mock_response
        result = await provider.generate("sys", "user")

    assert result.stop_reason == "max_tokens"
    assert result.provider_stop_reason == "MAX_TOKENS"


async def test_generate_token_counts():
    provider = GeminiProvider(api_key="fake-key")
    mock_response = _make_mock_response()

    with patch("google.genai.Client") as mock_client:
        mock_client.return_value.models.generate_content.return_value = mock_response
        result = await provider.generate("sys", "user")

    assert result.input_tokens == 100
    assert result.output_tokens == 50
    assert result.cached_tokens == 0


async def test_generate_counts_thinking_tokens_as_output_and_reports_them():
    provider = GeminiProvider(api_key="fake-key")
    mock_response = _make_mock_response()
    mock_response.usage_metadata.thoughts_token_count = 900
    mock_response.usage_metadata.total_token_count = 1050

    with patch("google.genai.Client") as mock_client:
        mock_client.return_value.models.generate_content.return_value = mock_response
        result = await provider.generate("sys", "user")

    assert result.input_tokens == 100
    assert result.output_tokens == 950
    assert result.cached_tokens == 0
    assert result.usage == {
        "prompt_token_count": 100,
        "candidates_token_count": 50,
        "thoughts_token_count": 900,
        "total_token_count": 1050,
    }


def test_usage_total_counts_thinking_tokens_and_ignores_invalid_values():
    usage = gemini_module._UsageTotal()
    usage.add(
        SimpleNamespace(
            prompt_token_count=100,
            candidates_token_count=50,
            thoughts_token_count=900,
        )
    )
    usage.add(SimpleNamespace(prompt_token_count=0, candidates_token_count=0))
    usage.add(
        SimpleNamespace(
            prompt_token_count=0,
            candidates_token_count=0,
            thoughts_token_count="900",
        )
    )

    assert usage.input_tokens == 100
    assert usage.output_tokens == 950

async def test_generate_passes_max_tokens():
    """The shared documentation output limit reaches Gemini's request config."""
    provider = GeminiProvider(api_key="fake-key")
    mock_response = _make_mock_response()
    captured: list = []

    def fake_generate_content(model, contents, config):
        captured.append(config)
        return mock_response

    with patch("google.genai.Client") as mock_client:
        mock_client.return_value.models.generate_content.side_effect = fake_generate_content
        await provider.generate("sys", "user", max_tokens=1234)

    assert captured[0].max_output_tokens == 1234


async def test_generate_forwards_thinking_level():
    gemini_module._GEMINI_THINKING_MODELS_BY_BASE[gemini_module._gemini_cache_key(None)] = {
        "gemini-3.5-flash-lite"
    }
    provider = GeminiProvider(api_key="fake-key")
    mock_response = _make_mock_response()
    captured: list = []

    def fake_generate_content(model, contents, config):
        captured.append(config)
        return mock_response

    with patch("google.genai.Client") as mock_client:
        mock_client.return_value.models.generate_content.side_effect = fake_generate_content
        await provider.generate("sys", "user", reasoning="high")

    assert captured[0].thinking_config.thinking_level.value == "HIGH"


# ---------------------------------------------------------------------------
# Error mapping
# ---------------------------------------------------------------------------


async def test_rate_limit_error_on_429():
    provider = GeminiProvider(api_key="fake-key")

    class FakeRateLimitError(Exception):
        status_code = 429

    with patch("google.genai.Client") as mock_client:
        mock_client.return_value.models.generate_content.side_effect = FakeRateLimitError(
            "quota exceeded"
        )
        with pytest.raises(RateLimitError):
            await provider.generate("sys", "user")


async def test_rate_limit_error_on_quota_message():
    provider = GeminiProvider(api_key="fake-key")

    with patch("google.genai.Client") as mock_client:
        mock_client.return_value.models.generate_content.side_effect = Exception(
            "quota exceeded for project"
        )
        with pytest.raises(RateLimitError):
            await provider.generate("sys", "user")


async def test_api_error_on_generic_exception():
    provider = GeminiProvider(api_key="fake-key")

    with patch("google.genai.Client") as mock_client:
        mock_client.return_value.models.generate_content.side_effect = Exception(
            "internal server error"
        )
        with pytest.raises(ProviderError):
            await provider.generate("sys", "user")


async def test_provider_error_message_includes_exception_type():
    provider = GeminiProvider(api_key="fake-key")

    class CustomError(Exception):
        pass

    with patch("google.genai.Client") as mock_client:
        mock_client.return_value.models.generate_content.side_effect = CustomError("bad request")
        with pytest.raises(ProviderError, match="CustomError"):
            await provider.generate("sys", "user")


async def test_stream_chat_ends_with_the_usage_of_its_calls():
    provider = GeminiProvider(api_key="fake-key")
    response = _make_mock_response()
    response.usage_metadata.thoughts_token_count = 900
    response.candidates[0].content.parts = [MagicMock(text="hi", function_call=None)]
    provider._client = MagicMock()
    provider._client.models.generate_content.return_value = response

    events = [e async for e in provider.stream_chat([], [], "sys")]

    assert [e.type for e in events] == ["text_delta", "stop", "usage"]
    assert (events[-1].input_tokens, events[-1].output_tokens) == (100, 950)


async def test_invalid_api_key_is_auth_and_not_retried():
    from repowise.core.providers.llm.error_hints import describe_provider_error

    provider = GeminiProvider(api_key="fake-key")

    class ClientError(Exception):
        code = 400

    with patch("google.genai.Client") as mock_client:
        generate = mock_client.return_value.models.generate_content
        generate.side_effect = ClientError(
            "400 INVALID_ARGUMENT. API key not valid. [reason: 'API_KEY_INVALID']"
        )
        with pytest.raises(ProviderError) as info:
            await provider.generate("sys", "user")

    assert generate.call_count == 1
    assert info.value.status_code == 400
    hint = describe_provider_error(info.value)
    assert hint is not None
    assert hint.kind == "auth"


def test_other_gemini_400_stays_unclassified():
    from repowise.core.providers.llm.error_hints import describe_provider_error

    error = ProviderError("gemini", "400 INVALID_ARGUMENT. bad schema", status_code=400)

    assert describe_provider_error(error) is None


# ---------------------------------------------------------------------------
# Thinking levels per model
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("model", "levels"),
    [
        ("gemini-3.5-flash-lite", ("minimal", "low", "medium", "high")),
        ("gemini-3.8-flash", ("low", "medium", "high")),
        ("gemini-3-pro-preview", ("low", "high")),
        ("gemini-3.1-flash-lite-image", ("minimal", "high")),
        # Think, but answer 400 to any thinking level.
        ("gemini-2.5-flash", ()),
        ("gemini-9-unknown", ("low", "medium", "high")),
    ],
)
def test_a_thinking_model_offers_only_the_levels_it_takes(monkeypatch, model, levels):
    listed = {gemini_module._gemini_cache_key(None): {model}}
    monkeypatch.setattr(gemini_module, "_GEMINI_THINKING_MODELS_BY_BASE", listed)
    option = gemini_module._gemini_model_option({"name": f"models/{model}", "thinking": True}, "x")

    assert option.reasoning_modes == ("auto", *levels)
    assert GeminiProvider(api_key="k", model=model).supported_reasoning_modes() == ("auto", *levels)
