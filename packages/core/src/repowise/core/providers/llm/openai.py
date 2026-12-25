"""OpenAI provider for repowise.

Supports all OpenAI Chat Completions models (GPT-4o, o1, o3, etc.).
Also works as a base for any OpenAI-compatible API endpoint via the
`base_url` parameter.

Recommended models (as of 2026):
    - gpt-6-luna     — fast, cheapest ($0.10/$0.50 per MTok) [default]
    - gpt-5.6-luna   — the previous default ($0.20/$1.20 per MTok)
    - gpt-6.1-terra  — better quality ($1/$5 per MTok)
    - gpt-6-sol      — highest quality ($2/$10 per MTok)
"""

from __future__ import annotations

import ipaddress
import os
import re
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

import structlog
from openai import AsyncOpenAI
from tenacity import RetryError, retry

from repowise.core.providers.llm.base import (
    LOCAL_CONTEXT_WINDOW,
    LOCAL_SERVER_API_KEY,
    BaseProvider,
    CacheHint,
    ChatStreamEvent,
    GeneratedResponse,
    ProviderError,
    ProviderModelOption,
    SdkClientOwner,
    ensure_reasoning_supported,
    fallback_model_option,
    provider_retry_stop,
    provider_retry_wait,
    provider_should_retry,
    record_generation_cost,
)
from repowise.core.providers.llm.openai_compat import (
    completion_to_response,
    stream_openai_chat,
    translate_openai_errors,
)
from repowise.core.providers.llm.specs import PROVIDER_SPECS
from repowise.core.rate_limiter import RateLimiter
from repowise.core.reasoning import ReasoningMode, normalize_reasoning

if TYPE_CHECKING:
    from repowise.core.generation.cost_tracker import CostTracker

log = structlog.get_logger(__name__)

_QWEN_THINKING_MODEL_MARKERS = ("qwen", "qwq")
_OPENAI_TEXT_MODEL_PREFIXES = ("gpt-", "o1", "o3", "o4")
_OPENAI_NON_TEXT_MARKERS = (
    "audio",
    "babbage",
    "dall-e",
    "davinci",
    "embedding",
    "image",
    "moderation",
    "sora",
    "tts",
    "transcribe",
    "whisper",
)


# GPT-6 models that refuse effort `none`: Astra, and everything from 6.1 on
# except Terra, the one later tier seen to take it on a live call.
_GPT6_WITHOUT_NONE = re.compile(r"gpt-6(\.\d+)?-astra|gpt-6\.\d+(?!\d|-terra)")


def _model_leaf(model: str) -> str:
    return model.rsplit("/", 1)[-1].lower()


def _supports_openai_reasoning_effort(model: str) -> bool:
    leaf = _model_leaf(model)
    return leaf.startswith(("gpt-5", "gpt-6", "o1", "o3", "o4"))


def _supports_chat_template_thinking_toggle(model: str) -> bool:
    leaf = _model_leaf(model)
    return any(marker in leaf for marker in _QWEN_THINKING_MODEL_MARKERS)


def _openai_supported_reasoning_modes(model: str) -> tuple[ReasoningMode, ...]:
    if _supports_chat_template_thinking_toggle(model):
        return ("off", "none")
    if not _supports_openai_reasoning_effort(model):
        return ()

    leaf = _model_leaf(model)
    if "codex-max" in leaf:
        return ("none", "medium", "high", "xhigh")
    if leaf.startswith("gpt-5.1"):
        return ("none", "low", "medium", "high")
    if leaf.startswith("gpt-5-pro"):
        return ("high",)
    if _GPT6_WITHOUT_NONE.match(leaf):
        return ("low", "medium", "high", "xhigh")
    if leaf.startswith(("gpt-5.6", "gpt-6")):
        # 5.6 dropped `minimal` and added `xhigh`. Must stay above the generic
        # `gpt-5` branch, which is a prefix of this one and would otherwise win
        # and offer `minimal`, which 5.6 rejects, and only on a live call.
        #
        # `max` is deliberately absent even though the model docs list it: the
        # API rejects it with `unsupported_value`, naming exactly the five
        # below. Verified live on both gpt-5.6-luna and gpt-5.6-sol
        # (2026-08-15). Family-level rather than per-model on the same
        # evidence: the two variants answered identically. The other
        # gpt-6 models answered the same way.
        return ("none", "low", "medium", "high", "xhigh")
    if leaf.startswith("gpt-5"):
        return ("minimal", "low", "medium", "high")
    return ("low", "medium", "high")


def _resolve_openai_reasoning_mode(reasoning: ReasoningMode, *, model: str) -> ReasoningMode:
    """Validate OpenAI-compatible reasoning support before retry handling."""
    return ensure_reasoning_supported(
        "openai",
        model,
        normalize_reasoning(reasoning),
        _openai_supported_reasoning_modes(model),
        detail=(
            "OpenAIProvider maps explicit efforts to OpenAI reasoning_effort "
            "for known reasoning model ids, and maps off/none to Qwen/QwQ "
            "chat_template_kwargs for OpenAI-compatible endpoints."
        ),
    )


def _openai_reasoning_kwargs(reasoning: ReasoningMode, *, model: str) -> dict[str, Any]:
    """Translate a validated repowise reasoning intent to OpenAI kwargs."""
    mode = normalize_reasoning(reasoning)
    if mode == "auto":
        return {}
    if _supports_chat_template_thinking_toggle(model) and mode in ("off", "none"):
        return {
            "extra_body": {
                "chat_template_kwargs": {
                    "enable_thinking": False,
                },
            },
        }
    if mode == "off":
        return {}
    # `max` is listed for completeness over ReasoningMode, not because any
    # OpenAI model accepts it today. None does, so the validation gate above
    # rejects it first. It is here so that whenever one does, adding it to that
    # model's tuple is the only edit needed: the previous shape passed
    # validation and then dropped the effort silently, which reads as "max
    # worked" while the request carried no reasoning_effort at all.
    if mode in ("none", "minimal", "low", "medium", "high", "xhigh", "max"):
        return {"reasoning_effort": mode}
    return {}


def _openai_temperature(model: str, requested: float) -> float:
    """Clamp temperature for models that only accept the default value.

    OpenAI's reasoning-era models (GPT-5+, o1/o3/o4) reject any explicit
    ``temperature`` other than the default of ``1``; sending our usual low
    sampling temperature returns a 400 ``unsupported_value`` error. For those
    models we force ``1.0`` and pass the requested value through otherwise.
    """
    if _supports_openai_reasoning_effort(model):
        return 1.0
    return requested


_OPENAI_API_URL = "https://api.openai.com/v1"


def _openai_chat_tool_kwargs(model: str, *, has_tools: bool) -> dict[str, Any]:
    """Return Chat Completions overrides required by tool-enabled models.

    GPT-5.6 and GPT-6 models default to a non-none reasoning effort. OpenAI recommends
    the Responses API for reasoning with tool-calling, while this provider's
    repository chat loop still uses Chat Completions. Keep the family's normal
    reasoning default for generation and only disable it when function tools
    are attached. Migrating the shared chat protocol is a separate change.

    A GPT-6 model that refuses ``none`` (``_GPT6_WITHOUT_NONE``) cannot call
    function tools through Chat Completions at any effort.
    """
    if (
        has_tools
        and _model_leaf(model).startswith(("gpt-5.6", "gpt-6"))
        and "none" in _openai_supported_reasoning_modes(model)
    ):
        return {"reasoning_effort": "none"}
    return {}


def _cached_prompt_tokens(response: Any) -> int:
    """Prompt tokens OpenAI served from its automatic prefix cache."""
    details = getattr(response.usage, "prompt_tokens_details", None) if response.usage else None
    return (getattr(details, "cached_tokens", 0) or 0) if details is not None else 0


def _is_openai_text_model(model_id: str, *, allow_namespaced: bool = False) -> bool:
    """Keep chat-capable ids, including arbitrary ids from custom gateways."""
    leaf = _model_leaf(model_id)
    if any(marker in leaf for marker in _OPENAI_NON_TEXT_MARKERS):
        return False
    return allow_namespaced or leaf.startswith(_OPENAI_TEXT_MODEL_PREFIXES)


def _is_loopback_url(base_url: str) -> bool:
    host = urlparse(base_url).hostname
    if not host:
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def needs_api_key(base_url: str | None) -> bool:
    """False for a local server, which runs on :data:`LOCAL_SERVER_API_KEY`."""
    return not (base_url and _is_loopback_url(base_url))


def _openai_option(
    model_id: str,
    *,
    fallback_model: str,
) -> ProviderModelOption:
    reasoning_modes = ("auto", *_openai_supported_reasoning_modes(model_id))
    notes = (
        "reasoning levels inferred; OpenAI /models does not advertise them"
        if len(reasoning_modes) > 1
        else ""
    )
    return ProviderModelOption(
        model=model_id,
        label=model_id,
        reasoning_modes=reasoning_modes,
        recommended=model_id == fallback_model,
        source="api",
        notes=notes,
    )


def _openai_model_options(
    api_key: str,
    base_url: str,
    fallback_model: str,
) -> tuple[ProviderModelOption, ...]:
    fallback = fallback_model_option(
        fallback_model,
        reasoning_modes=("auto", *_openai_supported_reasoning_modes(fallback_model)),
    )
    try:
        return _discover_openai_model_options(api_key, base_url, fallback_model)
    except Exception:
        return (fallback,)


def _discover_openai_model_options(
    api_key: str,
    base_url: str,
    fallback_model: str,
) -> tuple[ProviderModelOption, ...]:
    """Fetch model ids, raising when an endpoint cannot prove it is usable."""
    import httpx

    request_kwargs: dict[str, Any] = {
        "headers": {"Authorization": f"Bearer {api_key}"},
        "timeout": 5.0,
    }
    if _is_loopback_url(base_url):
        request_kwargs["trust_env"] = False
    response = httpx.get(f"{base_url.rstrip('/')}/models", **request_kwargs)
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise ValueError("the /models response does not contain a data list")
    data = payload["data"]

    model_ids = sorted(
        {
            model["id"]
            for model in data
            if isinstance(model, dict)
            and isinstance(model.get("id"), str)
            and _is_openai_text_model(
                model["id"],
                allow_namespaced=base_url.rstrip("/") != "https://api.openai.com/v1",
            )
        }
    )
    if not model_ids:
        raise ValueError("the /models response contains no text-generation models")

    return tuple(_openai_option(model_id, fallback_model=fallback_model) for model_id in model_ids)


class OpenAIProvider(SdkClientOwner, BaseProvider):
    """OpenAI Chat Completions provider.

    Args:
        api_key:   OpenAI API key. Falls back to OPENAI_API_KEY env var, and
                   is optional for a local (loopback) ``base_url``.
        model:     Model identifier. Defaults to the spec's default_model.
        base_url:  Optional custom base URL for OpenAI-compatible endpoints.
        rate_limiter: Optional RateLimiter instance.
    """

    def __init__(
        self,
        api_key: str | None = None,
        model: str = PROVIDER_SPECS["openai"].default_model,
        base_url: str | None = None,
        rate_limiter: RateLimiter | None = None,
        cost_tracker: CostTracker | None = None,
    ) -> None:
        resolved_base_url = base_url or os.environ.get("OPENAI_BASE_URL")
        resolved_key = api_key or os.environ.get("OPENAI_API_KEY")
        if not resolved_key and not needs_api_key(resolved_base_url):
            resolved_key = LOCAL_SERVER_API_KEY
        if not resolved_key:
            raise ProviderError(
                "openai",
                "No API key provided. Pass api_key= or set OPENAI_API_KEY.",
            )
        self._api_key = resolved_key
        self._base_url = resolved_base_url or _OPENAI_API_URL
        loopback = bool(resolved_base_url and _is_loopback_url(resolved_base_url))

        def _new_client() -> AsyncOpenAI:
            http_client = None
            if loopback:
                import httpx

                http_client = httpx.AsyncClient(trust_env=False)
            return AsyncOpenAI(
                api_key=resolved_key,
                base_url=resolved_base_url,
                http_client=http_client,
            )

        self._open_client(_new_client)
        self._model = model
        self._rate_limiter = rate_limiter
        self._cost_tracker = cost_tracker
        self._loopback = loopback

    @property
    def provider_name(self) -> str:
        return "openai"

    @property
    def model_name(self) -> str:
        return self._model

    def supported_reasoning_modes(self) -> tuple[ReasoningMode, ...]:
        return ("auto", *_openai_supported_reasoning_modes(self._model))

    def context_window(self) -> int | None:
        # A local server (LM Studio, llama.cpp, vLLM) does not report the
        # window it was started with, so assume a small one.
        return LOCAL_CONTEXT_WINDOW if self._loopback else None

    def available_model_options(self) -> tuple[ProviderModelOption, ...]:
        return _openai_model_options(self._api_key, self._base_url, self._model)

    def discover_model_options(self) -> tuple[ProviderModelOption, ...]:
        """Return live `/models` options or raise an actionable endpoint error."""
        return _discover_openai_model_options(self._api_key, self._base_url, self._model)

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
        # OpenAI auto-caches stable prompt prefixes >= 1024 tokens; hints are
        # informational only, so we accept and discard them.
        del cache_hints
        reasoning_mode = _resolve_openai_reasoning_mode(reasoning, model=self._model)
        if self._rate_limiter:
            await self._rate_limiter.acquire(estimated_tokens=max_tokens)

        log.debug(
            "openai.generate.start",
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
                "openai",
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
        kwargs: dict[str, Any] = {
            "model": self._model,
            "max_completion_tokens": max_tokens,
            "temperature": _openai_temperature(self._model, temperature),
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        kwargs.update(_openai_reasoning_kwargs(reasoning, model=self._model))
        with translate_openai_errors("openai"):
            response = await self._client.chat.completions.create(**kwargs)

        result = completion_to_response(response, cached_tokens=_cached_prompt_tokens(response))
        log.debug(
            "openai.generate.done",
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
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
        full_messages = [{"role": "system", "content": system_prompt}, *messages]
        kwargs: dict[str, Any] = {
            "model": self._model,
            "max_completion_tokens": max_tokens,
            "temperature": _openai_temperature(self._model, temperature),
            "messages": full_messages,
            "stream": True,
        }
        if self._base_url == _OPENAI_API_URL:
            # Without it the stream carries no usage chunk. Only the hosted API
            # is asked: an OpenAI-compatible server may reject the field.
            kwargs["stream_options"] = {"include_usage": True}
        if tools:
            kwargs["tools"] = tools
        kwargs.update(_openai_chat_tool_kwargs(self._model, has_tools=bool(tools)))

        async for event in stream_openai_chat(self._client, "openai", kwargs):
            yield event
