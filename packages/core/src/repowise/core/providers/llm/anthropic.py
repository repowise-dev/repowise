"""Anthropic provider for repowise.

Supports all Claude models. Prompt caching is applied automatically to system
prompts — Anthropic's API caches prompts > 1024 tokens and charges ~10% of
the normal input price on cache hits.

Recommended models (as of 2026):
    - claude-haiku-5-5   — fastest and cheapest (default; ample for doc pages)
    - claude-sonnet-5-6  — best quality/cost ratio
    - claude-opus-5-6    — highest quality, most expensive
"""

from __future__ import annotations

import asyncio
import os
import re
from collections.abc import AsyncIterator
from contextlib import AbstractContextManager
from typing import TYPE_CHECKING, Any

import structlog
from anthropic import APIStatusError as _AnthropicAPIStatusError
from anthropic import AsyncAnthropic
from anthropic import RateLimitError as _AnthropicRateLimitError
from tenacity import RetryError, retry

from repowise.core.providers.llm.base import (
    BaseProvider,
    CacheHint,
    ChatStreamEvent,
    ChatToolCall,
    GeneratedResponse,
    ProviderError,
    ProviderModelOption,
    SdkClientOwner,
    ensure_reasoning_supported,
    fallback_model_option,
    normalize_stop_reason,
    parse_tool_arguments,
    provider_retry_stop,
    provider_retry_wait,
    provider_should_retry,
    record_generation_cost,
    temperature_kwargs,
    translate_sdk_errors,
)
from repowise.core.providers.llm.specs import PROVIDER_SPECS
from repowise.core.rate_limiter import RateLimiter
from repowise.core.reasoning import ReasoningMode, normalize_reasoning

if TYPE_CHECKING:
    from repowise.core.generation.cost_tracker import CostTracker

log = structlog.get_logger(__name__)

_DEFAULT_BASE_URL = "https://api.anthropic.com"
_ANTHROPIC_EFFORTS: tuple[ReasoningMode, ...] = ("low", "medium", "high", "xhigh", "max")
# Base URL -> model id -> the efforts its Models API entry reports.
_ANTHROPIC_EFFORTS_BY_BASE: dict[str, dict[str, tuple[ReasoningMode, ...]]] = {}


def _anthropic_efforts(raw: dict[str, Any]) -> tuple[ReasoningMode, ...]:
    """The effort levels a ``/v1/models`` entry marks as supported."""
    capabilities = raw.get("capabilities")
    effort = capabilities.get("effort") if isinstance(capabilities, dict) else None
    if not isinstance(effort, dict) or effort.get("supported") is not True:
        return ()
    return tuple(
        level
        for level in _ANTHROPIC_EFFORTS
        if isinstance(effort.get(level), dict) and effort[level].get("supported") is True
    )


def _anthropic_model_options(
    api_key: str,
    base_url: str,
    fallback_model: str,
) -> tuple[ProviderModelOption, ...]:
    fallback = fallback_model_option(fallback_model)
    try:
        import httpx

        models_url = base_url.rstrip("/")
        if not models_url.endswith("/v1"):
            models_url = f"{models_url}/v1"
        response = httpx.get(
            f"{models_url}/models",
            headers={
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
            },
            # The default page holds 20 models, fewer than the API serves.
            params={"limit": 1000},
            timeout=5.0,
        )
        response.raise_for_status()
        data = response.json().get("data", [])
    except Exception:
        return (fallback,)

    if not isinstance(data, list):
        return (fallback,)

    options: list[ProviderModelOption] = []
    efforts_by_model: dict[str, tuple[ReasoningMode, ...]] = {}
    for raw in data:
        if not isinstance(raw, dict) or not isinstance(raw.get("id"), str):
            continue
        model_id = raw["id"]
        display_name = raw.get("display_name")
        efforts_by_model[model_id] = _anthropic_efforts(raw)
        # Older models are listed by dated id only; the API takes the short name too.
        efforts_by_model.setdefault(re.sub(r"-\d{8}$", "", model_id), efforts_by_model[model_id])
        options.append(
            ProviderModelOption(
                model=model_id,
                label=display_name if isinstance(display_name, str) else model_id,
                reasoning_modes=("auto", *efforts_by_model[model_id]),
                recommended=model_id == fallback_model,
                source="api",
            )
        )

    if not options:
        return (fallback,)

    _ANTHROPIC_EFFORTS_BY_BASE[base_url] = efforts_by_model
    return tuple(options)


class AnthropicProvider(SdkClientOwner, BaseProvider):
    """Anthropic Claude provider with automatic prompt caching.

    Args:
        api_key:      Anthropic API key. Falls back to ANTHROPIC_API_KEY env var.
        model:        Model identifier. Defaults to the spec's default_model.
        base_url:     Optional custom API base URL (for proxies/self-hosted endpoints).
        rate_limiter: Optional pre-configured RateLimiter. If None, no rate limiting
                      is applied (useful when the caller manages concurrency via semaphore).
    """

    def __init__(
        self,
        api_key: str | None = None,
        model: str = PROVIDER_SPECS["anthropic"].default_model,
        base_url: str | None = None,
        rate_limiter: RateLimiter | None = None,
        cost_tracker: CostTracker | None = None,
    ) -> None:
        resolved_key = api_key or os.environ.get("ANTHROPIC_API_KEY")
        if not resolved_key:
            raise ProviderError(
                "anthropic",
                "No API key provided. Pass api_key= or set ANTHROPIC_API_KEY.",
            )
        resolved_base_url = base_url or os.environ.get("ANTHROPIC_BASE_URL")
        self._api_key = resolved_key
        self._base_url = resolved_base_url or _DEFAULT_BASE_URL
        self._open_client(
            lambda: AsyncAnthropic(api_key=resolved_key, base_url=resolved_base_url)
        )
        self._model = model
        self._rate_limiter = rate_limiter
        self._cost_tracker = cost_tracker

    @property
    def provider_name(self) -> str:
        return "anthropic"

    @property
    def model_name(self) -> str:
        return self._model

    def available_model_options(self) -> tuple[ProviderModelOption, ...]:
        return _anthropic_model_options(self._api_key, self._base_url, self._model)

    # Short prose keeps the model's own setting. ``low`` is known only after a
    # listing, so the same call would otherwise change with what ran before it.
    auto_reasoning_is_lightest = True

    def _known_efforts(self) -> tuple[ReasoningMode, ...] | None:
        """Efforts for this model, or None when its Models API entry is not read yet."""
        return _ANTHROPIC_EFFORTS_BY_BASE.get(self._base_url, {}).get(self._model)

    def supported_reasoning_modes(self) -> tuple[ReasoningMode, ...]:
        # What a listing already told us; reading it here could block the event loop.
        return ("auto", *(self._known_efforts() or ()))

    async def _resolve_effort(self, reasoning: ReasoningMode) -> ReasoningMode:
        if normalize_reasoning(reasoning) == "auto":
            return "auto"
        if self._known_efforts() is None:
            await asyncio.to_thread(self.available_model_options)
        detail = "Effort levels are taken from the model's Models API entry."
        if self._known_efforts() is None:
            detail += " That entry could not be read, so check the model name or try again."
        return ensure_reasoning_supported(
            "anthropic",
            self._model,
            reasoning,
            self._known_efforts() or (),
            detail=detail,
        )

    async def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int = 4096,
        temperature: float = 0.3,
        request_id: str | None = None,
        reasoning: ReasoningMode = "auto",
        cache_hints: tuple[CacheHint, ...] = (),
    ) -> GeneratedResponse:
        effort = await self._resolve_effort(reasoning)
        if self._rate_limiter:
            await self._rate_limiter.acquire(estimated_tokens=max_tokens)

        log.debug(
            "anthropic.generate.start",
            model=self._model,
            max_tokens=max_tokens,
            request_id=request_id,
        )

        try:
            return await self._generate_with_retry(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                max_tokens=max_tokens,
                temperature=temperature,
                request_id=request_id,
                effort=effort,
                cache_hints=cache_hints,
            )
        except RetryError as exc:
            raise ProviderError(
                "anthropic",
                f"All retries exhausted: {exc}",
            ) from exc

    @retry(
        retry=provider_should_retry,
        stop=provider_retry_stop,
        wait=provider_retry_wait,
        reraise=True,
    )
    async def _generate_with_retry(
        self,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int,
        temperature: float,
        request_id: str | None,
        effort: ReasoningMode = "auto",
        cache_hints: tuple[CacheHint, ...] = (),
    ) -> GeneratedResponse:
        # extra_body: older SDK releases we allow have no output_config argument.
        effort_kwargs: dict[str, Any] = (
            {} if effort == "auto" else {"extra_body": {"output_config": {"effort": effort}}}
        )
        system_param, messages_param = _build_cached_payload(
            system_prompt, user_prompt, cache_hints
        )
        with _translate_anthropic_errors():
            response = await self._client.messages.create(
                model=self._model,
                max_tokens=max_tokens,
                system=system_param,
                messages=messages_param,
                **effort_kwargs,
                **temperature_kwargs(self._model, temperature),
            )

        uncached_input_tokens = response.usage.input_tokens or 0
        cached_tokens = getattr(response.usage, "cache_read_input_tokens", 0) or 0
        cache_creation_tokens = (
            getattr(response.usage, "cache_creation_input_tokens", 0) or 0
        )

        # The three are disjoint, so their sum is the prompt total represented by
        # input_tokens. cached_tokens remains the cache-read portion.
        input_tokens = uncached_input_tokens + cached_tokens + cache_creation_tokens

        stop_reason, provider_stop_reason = normalize_stop_reason(response.stop_reason)

        text_content = ""
        for block in response.content:
            if hasattr(block, "text"):
                text_content = block.text
                break

        result = GeneratedResponse(
            content=text_content,
            input_tokens=input_tokens,
            output_tokens=response.usage.output_tokens,
            cached_tokens=cached_tokens,
            stop_reason=stop_reason,
            provider_stop_reason=provider_stop_reason,
            usage={
                "input_tokens": input_tokens,
                "output_tokens": response.usage.output_tokens,
                "cache_creation_input_tokens": cache_creation_tokens,
                "cache_read_input_tokens": cached_tokens,
            },
        )
        log.debug(
            "anthropic.generate.done",
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            cached_tokens=result.cached_tokens,
            request_id=request_id,
        )

        await record_generation_cost(self._cost_tracker, model=self._model, result=result)
        return result

    # --- ChatProvider protocol implementation ---

    async def stream_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        system_prompt: str,
        max_tokens: int = 8192,
        temperature: float = 0.7,
        request_id: str | None = None,
        tool_executor: Any | None = None,
    ) -> AsyncIterator[ChatStreamEvent]:
        # Convert OpenAI-format tools and messages to Anthropic format
        anthropic_tools = [_to_anthropic_tool(t) for t in tools]
        anthropic_messages = _to_anthropic_messages(messages)

        # Tools and the system prompt are the same on every call of a tool loop,
        # so a breakpoint on the system block lets later calls read them from cache.
        system_param: Any = system_prompt
        if system_prompt:
            system_param = [
                {"type": "text", "text": system_prompt, "cache_control": {"type": "ephemeral"}}
            ]
        kwargs: dict[str, Any] = {
            "model": self._model,
            "max_tokens": max_tokens,
            "system": system_param,
            "messages": anthropic_messages,
            **temperature_kwargs(self._model, temperature),
        }
        if anthropic_tools:
            kwargs["tools"] = anthropic_tools

        with _translate_anthropic_errors():
            async with self._client.messages.stream(**kwargs) as stream:
                async for event in _iter_anthropic_stream_events(stream):
                    yield event
                final = await stream.get_final_message()
                blocks = _thinking_turn_blocks(final)
                if blocks:
                    yield ChatStreamEvent(type="assistant_content", content_blocks=blocks)
                usage = _final_usage(final)
                if usage is not None:
                    yield usage


def _translate_anthropic_errors() -> AbstractContextManager[None]:
    return translate_sdk_errors(
        "anthropic",
        rate_limit_error=_AnthropicRateLimitError,
        status_error=_AnthropicAPIStatusError,
    )


def _thinking_turn_blocks(message: Any) -> list[dict[str, Any]] | None:
    """The turn's content blocks as params, when it holds thinking to replay.

    Models that think by default (Haiku 5.5 and later) lose their reasoning
    mid tool loop unless the tool-calling turn is sent back unmodified, so
    the whole turn is kept rather than rebuilt from its text and tool calls.
    """
    content = message.content
    if not any(block.type in ("thinking", "redacted_thinking") for block in content):
        return None
    return [block.to_dict(exclude_none=True) for block in content]


def _to_anthropic_tool(tool: dict[str, Any]) -> dict[str, Any]:
    """Convert one OpenAI-format tool definition to Anthropic's shape."""
    fn = tool.get("function", tool)
    return {
        "name": fn["name"],
        "description": fn.get("description", ""),
        "input_schema": fn.get("parameters", {}),
    }


async def _iter_anthropic_stream_events(stream: Any) -> AsyncIterator[ChatStreamEvent]:
    """Map Anthropic message-stream events to ``ChatStreamEvent``s.

    A ``tool_use`` block streams its input as JSON fragments between its
    start and stop events; it is emitted whole at ``content_block_stop``.
    """
    tool_id: str | None = None
    tool_name: str | None = None
    tool_input_json = ""

    async for event in stream:
        if event.type == "content_block_start":
            block = event.content_block
            if getattr(block, "type", None) == "tool_use":
                tool_id, tool_name, tool_input_json = block.id, block.name, ""
        elif event.type == "content_block_delta":
            delta_type = getattr(event.delta, "type", None)
            if delta_type == "text_delta":
                yield ChatStreamEvent(type="text_delta", text=event.delta.text)
            elif delta_type == "input_json_delta":
                tool_input_json += event.delta.partial_json
        elif event.type == "content_block_stop":
            if tool_name:
                yield ChatStreamEvent(
                    type="tool_start",
                    tool_call=ChatToolCall(
                        id=tool_id or "",
                        name=tool_name,
                        arguments=parse_tool_arguments(tool_input_json),
                    ),
                )
                tool_id, tool_name, tool_input_json = None, None, ""
        elif event.type == "message_delta":
            for message_event in _message_delta_events(event):
                yield message_event
        # message_stop needs nothing: the stop was already yielded via message_delta.


def _message_delta_events(event: Any) -> list[ChatStreamEvent]:
    """The stop event carried by a ``message_delta``; usage is read once, at the end."""
    stop = getattr(event.delta, "stop_reason", None)
    return [ChatStreamEvent(type="stop", stop_reason=stop)] if stop else []


def _final_usage(message: Any) -> ChatStreamEvent | None:
    """The call's ``usage`` event from the final message, cache reads and writes
    counted as input as ``generate`` does; None when the SDK reported none."""
    usage = getattr(message, "usage", None)
    counts = [
        getattr(usage, key, None)
        for key in (
            "input_tokens",
            "output_tokens",
            "cache_read_input_tokens",
            "cache_creation_input_tokens",
        )
    ]
    if not isinstance(counts[0], int) or not isinstance(counts[1], int):
        return None
    cached = sum(c for c in counts[2:] if isinstance(c, int))
    return ChatStreamEvent(
        type="usage", input_tokens=counts[0] + cached, output_tokens=counts[1]
    )


def _build_cached_payload(
    system_prompt: str,
    user_prompt: str,
    cache_hints: tuple[CacheHint, ...],
) -> tuple[Any, list[dict[str, Any]]]:
    """Translate cache hints into Anthropic-format system/messages blocks.

    Without hints, returns the plain (system_string, [{user content}]) form.
    With hints, returns content-block lists tagged with cache_control.
    Anthropic enforces a hard limit of 4 cache breakpoints — we honor at most
    two (system, then optional user prefix), matching the supported segments.
    """
    if not cache_hints:
        return system_prompt, [{"role": "user", "content": user_prompt}]

    system_param: Any = system_prompt
    if any(h.segment == "system" for h in cache_hints) and system_prompt:
        system_param = [
            {
                "type": "text",
                "text": system_prompt,
                "cache_control": {"type": "ephemeral"},
            }
        ]

    user_prefix_hint = next(
        (h for h in cache_hints if h.segment == "user_prefix" and h.prefix_chars > 0),
        None,
    )
    if user_prefix_hint is not None and user_prefix_hint.prefix_chars < len(user_prompt):
        prefix = user_prompt[: user_prefix_hint.prefix_chars]
        rest = user_prompt[user_prefix_hint.prefix_chars :]
        user_content: Any = [
            {"type": "text", "text": prefix, "cache_control": {"type": "ephemeral"}},
            {"type": "text", "text": rest},
        ]
    else:
        user_content = user_prompt

    return system_param, [{"role": "user", "content": user_content}]


def _to_anthropic_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert OpenAI-format messages to Anthropic format.

    Key differences:
    - Anthropic has no 'system' role in messages (handled via top-level param)
    - Tool results go as 'user' messages with tool_result content blocks
    - assistant tool_calls become content blocks with type=tool_use
    """
    result: list[dict[str, Any]] = []
    for msg in messages:
        role = msg.get("role", "")
        if role == "system":
            continue  # Handled via system= parameter

        if role == "tool":
            # OpenAI tool result → Anthropic user message with tool_result block
            result.append(
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": msg.get("tool_call_id", ""),
                            "content": msg.get("content", ""),
                        }
                    ],
                }
            )
        elif role == "assistant" and msg.get("provider_content"):
            result.append({"role": "assistant", "content": msg["provider_content"]})
        elif role == "assistant":
            content_blocks: list[dict[str, Any]] = []
            # Text content
            text = msg.get("content")
            if text:
                content_blocks.append({"type": "text", "text": text})
            # Tool calls
            for tc in msg.get("tool_calls", []):
                fn = tc.get("function", {})
                args = fn.get("arguments", "{}")
                if isinstance(args, str):
                    args = parse_tool_arguments(args)
                content_blocks.append(
                    {
                        "type": "tool_use",
                        "id": tc.get("id", ""),
                        "name": fn.get("name", ""),
                        "input": args,
                    }
                )
            if content_blocks:
                result.append({"role": "assistant", "content": content_blocks})
        else:
            # User message
            result.append({"role": "user", "content": msg.get("content", "")})

    return result
