"""Gemini provider for repowise using the native google-genai SDK.

Uses the same google-genai SDK as GeminiEmbedder for consistency.
Runs the synchronous SDK call in a thread pool to avoid blocking asyncio.

Recommended models:
    - gemini-3.5-flash-lite  — fast + cheap (default)
    - gemini-3.8-flash       — higher quality
    - gemini-4-argon         — highest quality
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any

import structlog
from tenacity import RetryError, retry

from repowise.core.providers.llm.base import (
    BaseProvider,
    ChatStreamEvent,
    ChatToolCall,
    GeneratedResponse,
    ProviderError,
    ProviderModelOption,
    RateLimitError,
    ensure_reasoning_supported,
    fallback_model_option,
    normalize_stop_reason,
    parse_tool_arguments,
    provider_retry_stop,
    provider_retry_wait,
    provider_should_retry,
    record_generation_cost,
)
from repowise.core.providers.llm.specs import PROVIDER_SPECS
from repowise.core.rate_limiter import RateLimiter
from repowise.core.reasoning import ReasoningMode, normalize_reasoning

if TYPE_CHECKING:
    from repowise.core.generation.cost_tracker import CostTracker

# Suppress "Both GOOGLE_API_KEY and GEMINI_API_KEY are set" from google-genai SDK.
# We resolve and pass the key explicitly, so the env-var conflict warning is noise.
logging.getLogger("google_genai._api_client").setLevel(logging.ERROR)

log = structlog.get_logger(__name__)

_DEFAULT_MODELS_URL = "https://generativelanguage.googleapis.com/v1beta/models"
# models.list says only whether a model thinks, not which levels it takes. These
# come from the "Levels Supported" table at ai.google.dev/gemini-api/docs/thinking;
# the first matching prefix wins, and an unlisted model gets the levels common to
# nearly all of them.
_GEMINI_DEFAULT_LEVELS: tuple[ReasoningMode, ...] = ("low", "medium", "high")
_GEMINI_ALL_LEVELS: tuple[ReasoningMode, ...] = ("minimal", *_GEMINI_DEFAULT_LEVELS)
_GEMINI_LEVELS_BY_PREFIX: tuple[tuple[str, tuple[ReasoningMode, ...]], ...] = (
    # 2.5 models think but answer 400 "Thinking level is not supported".
    ("gemini-2.5", ()),
    ("gemini-3-pro-preview", ("low", "high")),
    ("gemini-3-flash-preview", _GEMINI_ALL_LEVELS),
    ("gemini-3.1-flash-lite-image", ("minimal", "high")),
    ("gemini-3.1-flash-lite", _GEMINI_ALL_LEVELS),
    ("gemini-3.5-flash-lite", _GEMINI_ALL_LEVELS),
    ("gemini-3.6-flash", _GEMINI_ALL_LEVELS),
    ("gemini-helium", _GEMINI_ALL_LEVELS),
    ("gemini-nano-banana", ("minimal", "medium", "high")),
)
_GEMINI_THINKING_MODELS_BY_BASE: dict[str, set[str]] = {}


def _gemini_retry_delay(exc_str: str) -> float | None:
    """Extract the ``retryDelay`` hint from a google-genai 429 error string.

    Quota errors embed RetryInfo like ``'retryDelay': '21s'`` in the error
    details. Best-effort: returns ``None`` when absent.
    """
    import re

    match = re.search(r"retryDelay['\"]?\s*:\s*['\"]?(\d+(?:\.\d+)?)s", exc_str)
    if match:
        try:
            seconds = float(match.group(1))
            return seconds if 0 < seconds <= 600 else None
        except ValueError:
            return None
    return None


def _gemini_thinking_levels(model: str) -> tuple[ReasoningMode, ...]:
    """The thinking levels *model* takes, given that it thinks."""
    return next(
        (levels for prefix, levels in _GEMINI_LEVELS_BY_PREFIX if model.startswith(prefix)),
        _GEMINI_DEFAULT_LEVELS,
    )


def _gemini_cache_key(base_url: str | None) -> str:
    return (base_url or _DEFAULT_MODELS_URL).rstrip("/")


def _gemini_supported_reasoning_modes(
    model: str,
    *,
    base_url: str | None,
) -> tuple[ReasoningMode, ...]:
    if model in _GEMINI_THINKING_MODELS_BY_BASE.get(_gemini_cache_key(base_url), set()):
        return _gemini_thinking_levels(model)
    return ()


def _resolve_gemini_reasoning_mode(
    reasoning: ReasoningMode,
    *,
    model: str,
    base_url: str | None,
) -> ReasoningMode:
    return ensure_reasoning_supported(
        "gemini",
        model,
        normalize_reasoning(reasoning),
        _gemini_supported_reasoning_modes(model, base_url=base_url),
        detail=(
            "Gemini reasoning options are exposed only for models whose "
            "models.list entry advertises thinking support, at the levels "
            "Google documents for the model."
        ),
    )


def _gemini_thinking_config(reasoning: ReasoningMode, genai_types: Any) -> object | None:
    mode = normalize_reasoning(reasoning)
    if mode == "auto":
        return None
    levels = {
        "minimal": genai_types.ThinkingLevel.MINIMAL,
        "low": genai_types.ThinkingLevel.LOW,
        "medium": genai_types.ThinkingLevel.MEDIUM,
        "high": genai_types.ThinkingLevel.HIGH,
    }
    return genai_types.ThinkingConfig(thinking_level=levels[mode])


def _gemini_model_options(
    api_key: str,
    base_url: str | None,
    fallback_model: str,
) -> tuple[ProviderModelOption, ...]:
    fallback = fallback_model_option(fallback_model)
    try:
        models = _list_gemini_models(api_key, base_url)
    except Exception:
        return (fallback,)

    options: list[ProviderModelOption] = []
    thinking_models: set[str] = set()
    for raw in models:
        option = _gemini_model_option(raw, fallback_model)
        if option is None:
            continue
        options.append(option)
        if len(option.reasoning_modes) > 1:
            thinking_models.add(option.model)

    if thinking_models:
        _GEMINI_THINKING_MODELS_BY_BASE[_gemini_cache_key(base_url)] = thinking_models

    if not options:
        return (fallback,)

    options.sort(key=lambda option: option.model)
    return tuple(options)


def _list_gemini_models(api_key: str, base_url: str | None) -> list[dict[str, Any]]:
    """Page through ``models.list``; raises when any page cannot be fetched."""
    import httpx

    url = f"{base_url.rstrip('/')}/models" if base_url else _DEFAULT_MODELS_URL
    models: list[dict[str, Any]] = []
    page_token: str | None = None
    while True:
        params: dict[str, str | int] = {"pageSize": 1000}
        if page_token:
            params["pageToken"] = page_token
        response = httpx.get(
            url,
            headers={"x-goog-api-key": api_key},
            params=params,
            timeout=5.0,
        )
        response.raise_for_status()
        payload = response.json()
        raw_models = payload.get("models", [])
        if isinstance(raw_models, list):
            models.extend(raw for raw in raw_models if isinstance(raw, dict))
        page_token = payload.get("nextPageToken")
        if not isinstance(page_token, str) or not page_token:
            return models


def _gemini_model_option(raw: dict[str, Any], fallback_model: str) -> ProviderModelOption | None:
    """One ``models.list`` entry as an option, or ``None`` if it cannot generate text."""
    name = raw.get("name")
    if not isinstance(name, str):
        return None
    methods = raw.get("supportedGenerationMethods")
    if isinstance(methods, list) and "generateContent" not in methods:
        return None
    model_id = name.removeprefix("models/")
    display_name = raw.get("displayName")
    has_thinking = raw.get("thinking") is True
    return ProviderModelOption(
        model=model_id,
        label=display_name if isinstance(display_name, str) else model_id,
        reasoning_modes=("auto", *(_gemini_thinking_levels(model_id) if has_thinking else ())),
        recommended=model_id == fallback_model,
        source="api",
        notes=(
            "generateContent; thinking advertised by models.list"
            if has_thinking
            else "generateContent"
        ),
    )


def _gemini_error(exc: Exception) -> ProviderError:
    """Classify a google-genai failure; quota errors become ``RateLimitError``.

    The SDK does not type its 429s consistently, so the status attribute and
    the message text are both consulted. Other failures keep the SDK status.
    """
    exc_str = str(exc)
    status_code = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    if status_code == 429 or "429" in exc_str or "quota" in exc_str.lower():
        return RateLimitError(
            "gemini",
            exc_str,
            status_code=429,
            retry_after=_gemini_retry_delay(exc_str),
        )
    return ProviderError(
        "gemini",
        f"{type(exc).__name__}: {exc_str}",
        status_code=status_code if isinstance(status_code, int) else None,
    )


class GeminiProvider(BaseProvider):
    """Native Gemini provider using the google-genai SDK.

    Args:
        model:        Gemini model name. Defaults to the spec's default_model.
        api_key:      Google API key. Falls back to GEMINI_API_KEY or GOOGLE_API_KEY env var.
        base_url:     Optional custom base URL (e.g., for proxy/self-hosted endpoints).
        rate_limiter: Optional RateLimiter instance.
        cost_tracker: Optional CostTracker for recording token usage and cost.
    """

    def __init__(
        self,
        model: str = PROVIDER_SPECS["gemini"].default_model,
        api_key: str | None = None,
        base_url: str | None = None,
        rate_limiter: RateLimiter | None = None,
        cost_tracker: CostTracker | None = None,
    ) -> None:
        self._model = model
        self._api_key = (
            api_key or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        )
        if not self._api_key:
            raise ProviderError(
                "gemini",
                "No API key found. Pass api_key= or set GEMINI_API_KEY / GOOGLE_API_KEY env var.",
            )
        self._base_url = base_url or os.environ.get("GEMINI_BASE_URL")
        self._rate_limiter = rate_limiter
        self._cost_tracker = cost_tracker
        self._client: object | None = None  # cached; created once on first call

    @property
    def provider_name(self) -> str:
        return "gemini"

    @property
    def model_name(self) -> str:
        return self._model

    def supported_reasoning_modes(self) -> tuple[ReasoningMode, ...]:
        return (
            "auto",
            *_gemini_supported_reasoning_modes(
                self._model,
                base_url=self._base_url,
            ),
        )

    def available_model_options(self) -> tuple[ProviderModelOption, ...]:
        return _gemini_model_options(self._api_key, self._base_url, self._model)

    async def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int = 4096,
        temperature: float = 0.3,
        request_id: str | None = None,
        reasoning: ReasoningMode = "auto",
        cache_hints: tuple = (),
    ) -> GeneratedResponse:
        if normalize_reasoning(reasoning) != "auto" and not _gemini_supported_reasoning_modes(
            self._model,
            base_url=self._base_url,
        ):
            # available_model_options() does blocking, paginated HTTP discovery to
            # populate the thinking-model cache; keep it off the event loop.
            await asyncio.to_thread(self.available_model_options)
        reasoning_mode = _resolve_gemini_reasoning_mode(
            reasoning,
            model=self._model,
            base_url=self._base_url,
        )
        if self._rate_limiter:
            await self._rate_limiter.acquire(estimated_tokens=max_tokens)

        log.debug(
            "gemini.generate.start",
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
                reasoning=reasoning_mode,
            )
        except RetryError as exc:
            raise ProviderError(
                "gemini",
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
        reasoning: ReasoningMode,
    ) -> GeneratedResponse:
        # Capture self attrs for thread safety (avoids closing over self)
        model = self._model
        api_key = self._api_key
        base_url = self._base_url

        def _call_sync() -> GeneratedResponse:
            from google import genai  # type: ignore[import-untyped]
            from google.genai import types as genai_types  # type: ignore[import-untyped]

            client = self._ensure_client(genai, genai_types, api_key, base_url)
            try:
                thinking_config = _gemini_thinking_config(reasoning, genai_types)
                config_kwargs: dict[str, Any] = {
                    "system_instruction": system_prompt,
                    "temperature": temperature,
                    "max_output_tokens": max_tokens,
                }
                if thinking_config is not None:
                    config_kwargs["thinking_config"] = thinking_config

                response = client.models.generate_content(
                    model=model,
                    contents=user_prompt,
                    config=genai_types.GenerateContentConfig(**config_kwargs),
                )
            except Exception as exc:
                raise _gemini_error(exc) from exc

            usage = response.usage_metadata
            candidate = response.candidates[0] if response.candidates else None
            stop_reason, provider_stop_reason = normalize_stop_reason(
                getattr(candidate, "finish_reason", None)
            )
            thoughts_token_count = _thought_token_count(usage)
            return GeneratedResponse(
                content=response.text or "",
                input_tokens=getattr(usage, "prompt_token_count", 0) or 0,
                output_tokens=(getattr(usage, "candidates_token_count", 0) or 0)
                + thoughts_token_count,
                cached_tokens=getattr(usage, "cached_content_token_count", 0) or 0,
                stop_reason=stop_reason,
                provider_stop_reason=provider_stop_reason,
                usage={
                    "prompt_token_count": getattr(usage, "prompt_token_count", 0) or 0,
                    "candidates_token_count": getattr(usage, "candidates_token_count", 0) or 0,
                    "thoughts_token_count": thoughts_token_count,
                    "total_token_count": getattr(usage, "total_token_count", 0) or 0,
                }
                if usage
                else {},
            )

        try:
            result = await asyncio.to_thread(_call_sync)
        except (RateLimitError, ProviderError):
            raise
        except Exception as exc:
            raise ProviderError("gemini", f"{type(exc).__name__}: {exc}") from exc

        log.debug(
            "gemini.generate.done",
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            request_id=request_id,
        )

        await record_generation_cost(self._cost_tracker, model=self._model, result=result)
        return result

    async def aclose(self) -> None:
        """Drop the cached ``genai.Client`` so the next event loop builds its own.

        Calls go through the SDK's sync client on a worker thread, but the
        client object also carries an async one, and ``run_async`` gives each
        step a new loop (issue #2946). A client somebody put in place of the
        SDK's (a test double) is left where it is.
        """
        client = self._client
        if client is None or not type(client).__module__.startswith("google."):
            return
        self._client = None
        close = getattr(client, "close", None)
        if callable(close):
            await asyncio.to_thread(close)

    def _ensure_client(
        self, genai: Any, genai_types: Any, api_key: str | None, base_url: str | None
    ) -> Any:
        """Create the google-genai client once, tolerating SDKs without ``base_url``."""
        if self._client is not None:
            return self._client
        client_kwargs: dict[str, Any] = {"api_key": api_key}
        http_opts = None
        if base_url:
            try:
                http_opts = genai_types.HttpOptions(base_url=base_url)
            except TypeError:
                log.warning("gemini.http_options.base_url_unsupported", base_url=base_url)

        if http_opts is None:
            self._client = genai.Client(**client_kwargs)
            return self._client
        try:
            self._client = genai.Client(**client_kwargs, http_options=http_opts)
        except TypeError:
            log.warning("gemini.client.http_options_unsupported", base_url=base_url)
            self._client = genai.Client(**client_kwargs)
        return self._client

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
        """Stream chat using Gemini's native generate_content.

        Gemini requires thought_signature to be preserved on function_call
        parts when sending them back. To handle this, we use non-streaming
        generate_content and run the full agentic loop internally using
        native Content objects (which preserve thought signatures). The
        tool_executor callback is required for Gemini — if not provided
        and the model requests tool calls, a stop event with tool_use is
        yielded and the caller must handle it (though this will fail on
        the next round-trip due to missing thought signatures).
        """
        model_name = self._model
        api_key = self._api_key
        base_url = self._base_url

        def _call_sync(contents, config):
            """Single Gemini generate_content call in thread."""
            from google import genai  # type: ignore[import-untyped]
            from google.genai import types as genai_types  # type: ignore[import-untyped]

            if self._client is None:
                http_opts = genai_types.HttpOptions(base_url=base_url) if base_url else None
                self._client = genai.Client(api_key=api_key, http_options=http_opts)
            client = self._client
            try:
                response = client.models.generate_content(
                    model=model_name,
                    contents=contents,
                    config=config,
                )
            except Exception as exc:
                raise _gemini_error(exc) from exc
            return response

        from google.genai import types as genai_types  # type: ignore[import-untyped]

        gemini_tools = _to_gemini_tools(tools, genai_types)

        config = genai_types.GenerateContentConfig(
            system_instruction=system_prompt,
            temperature=temperature,
            tools=gemini_tools,
        )

        # Convert initial OpenAI messages to Gemini native Content objects
        contents = _to_gemini_contents(messages)

        max_loops = 10
        usage = _UsageTotal()
        for _ in range(max_loops):
            # Call Gemini
            try:
                response = await asyncio.to_thread(_call_sync, contents, config)
            except (RateLimitError, ProviderError):
                raise
            except Exception as exc:
                raise ProviderError("gemini", f"{type(exc).__name__}: {exc}") from exc
            usage.add(getattr(response, "usage_metadata", None))

            if not response.candidates:
                yield ChatStreamEvent(type="stop", stop_reason="end_turn")
                break

            # The model's response content — preserved as-is for the next turn
            model_content = response.candidates[0].content

            part_events, function_calls_found = _response_part_events(model_content)
            for event in part_events:
                yield event

            if not function_calls_found:
                yield ChatStreamEvent(type="stop", stop_reason="end_turn")
                break

            # If no tool_executor, yield stop and let the caller handle
            # (will break on next round-trip due to thought_signature, but
            # this is a fallback)
            if tool_executor is None:
                yield ChatStreamEvent(type="stop", stop_reason="tool_use")
                break

            # Execute tools and build function_response parts
            # Append the model's response (with thought signatures) to contents
            contents.append(model_content)

            response_parts = []
            for tc_id, name, args in function_calls_found:
                result = await tool_executor(name, args)
                yield ChatStreamEvent(
                    type="tool_result",
                    tool_call=ChatToolCall(id=tc_id, name=name, arguments=args),
                    tool_result_data=result,
                )
                response_parts.append(
                    genai_types.Part.from_function_response(
                        name=name,
                        response=result,
                    )
                )

            # Append tool results as a user turn
            contents.append(genai_types.Content(role="user", parts=response_parts))
            # Loop back to get the model's text response
        else:
            # Max loops reached
            yield ChatStreamEvent(type="stop", stop_reason="end_turn")
        if usage.reported:
            yield ChatStreamEvent(
                type="usage", input_tokens=usage.input_tokens, output_tokens=usage.output_tokens
            )


def _thought_token_count(metadata: Any) -> int:
    """Return a valid Gemini thinking-token count, or zero when it is malformed."""
    value = getattr(metadata, "thoughts_token_count", None)
    return value if type(value) is int and value >= 0 else 0


class _UsageTotal:
    """Token counts summed over the internal tool loop's calls."""

    def __init__(self) -> None:
        self.input_tokens = 0
        self.output_tokens = 0
        self.reported = False

    def add(self, metadata: Any) -> None:
        prompt = getattr(metadata, "prompt_token_count", None)
        output = getattr(metadata, "candidates_token_count", None)
        if isinstance(prompt, int):
            self.input_tokens += prompt
            self.output_tokens += (output if isinstance(output, int) else 0) + _thought_token_count(metadata)
            self.reported = True


def _strip_unsupported_schema_keys(schema: Any) -> Any:
    """Recursively drop JSON Schema keys Gemini's ``Schema`` proto lacks.

    Pydantic renders ``dict[str, Any]`` parameters as ``additionalProperties``,
    which the Gemini API rejects with 400 INVALID_ARGUMENT for the whole
    request. The key is meaningless for Gemini anyway, so it is removed.
    """
    if isinstance(schema, dict):
        return {
            key: _strip_unsupported_schema_keys(value)
            for key, value in schema.items()
            if key != "additionalProperties"
        }
    if isinstance(schema, list):
        return [_strip_unsupported_schema_keys(item) for item in schema]
    return schema


def _to_gemini_tools(tools: list[dict[str, Any]], genai_types: Any) -> list[Any] | None:
    """Convert OpenAI-format tool definitions to one Gemini ``Tool``."""
    if not tools:
        return None
    declarations = []
    for t in tools:
        fn = t.get("function", t)
        params = fn.get("parameters", {})
        declarations.append(
            genai_types.FunctionDeclaration(
                name=fn["name"],
                description=fn.get("description", ""),
                parameters=_strip_unsupported_schema_keys(params) if params else None,
            )
        )
    return [genai_types.Tool(function_declarations=declarations)]


def _response_part_events(
    model_content: Any,
) -> tuple[list[ChatStreamEvent], list[tuple[str, str, dict]]]:
    """Text and tool-call events for one model turn, in part order.

    Also returns the requested calls as ``(id, name, args)`` so the caller can
    execute them. Gemini assigns no call ids, so one is minted per part.
    """
    events: list[ChatStreamEvent] = []
    function_calls: list[tuple[str, str, dict]] = []
    for part in model_content.parts:
        if hasattr(part, "text") and part.text:
            events.append(ChatStreamEvent(type="text_delta", text=part.text))
        elif hasattr(part, "function_call") and part.function_call:
            fc = part.function_call
            args = dict(fc.args) if fc.args else {}
            tc_id = f"gemini-{fc.name}-{id(part)}"
            function_calls.append((tc_id, fc.name, args))
            events.append(
                ChatStreamEvent(
                    type="tool_start",
                    tool_call=ChatToolCall(id=tc_id, name=fc.name, arguments=args),
                )
            )
    return events, function_calls


def _to_gemini_contents(messages: list[dict[str, Any]]) -> list:
    """Convert OpenAI-format messages to Gemini Content objects.

    Only used for the initial history conversion. Subsequent tool-call
    round-trips use native Gemini Content objects (preserving thought
    signatures).
    """
    from google.genai import types as genai_types  # type: ignore[import-untyped]

    contents = []
    for msg in messages:
        role = msg.get("role", "")
        if role == "system":
            continue  # Handled via system_instruction

        gemini_role = "model" if role == "assistant" else "user"
        if role == "tool":
            parts = [_tool_result_part(msg, genai_types)]
        elif role == "assistant":
            parts = _assistant_parts(msg, genai_types)
        else:
            parts = [genai_types.Part.from_text(text=msg.get("content", ""))]

        if parts:
            contents.append(genai_types.Content(role=gemini_role, parts=parts))

    return contents


def _tool_result_part(msg: dict[str, Any], genai_types: Any) -> Any:
    """An OpenAI ``tool`` message as a Gemini function_response part."""
    content_str = msg.get("content", "{}")
    try:
        response_data = json.loads(content_str) if isinstance(content_str, str) else content_str
    except Exception:
        response_data = {"result": content_str}
    return genai_types.Part.from_function_response(
        name=msg.get("name", "unknown"),
        response=response_data,
    )


def _assistant_parts(msg: dict[str, Any], genai_types: Any) -> list[Any]:
    """An OpenAI ``assistant`` message as Gemini text and function_call parts."""
    parts = []
    text = msg.get("content")
    if text:
        parts.append(genai_types.Part.from_text(text=text))
    for tc in msg.get("tool_calls", []):
        fn = tc.get("function", {})
        args = fn.get("arguments", "{}")
        if isinstance(args, str):
            args = parse_tool_arguments(args)
        parts.append(
            genai_types.Part.from_function_call(
                name=fn.get("name", ""),
                args=args,
            )
        )
    return parts
