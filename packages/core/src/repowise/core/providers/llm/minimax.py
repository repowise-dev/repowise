"""MiniMax provider for repowise.

Access MiniMax models via the MiniMax OpenAI-compatible API at
https://api.minimax.io/v1. The API follows the OpenAI chat-completions shape —
this provider uses the openai Python SDK with a custom base_url, the same
pattern as DeepSeekProvider and KimiProvider.

Regions:
    - global  → https://api.minimax.io/v1   (default)
    - CN       → https://api.minimaxi.com/v1  (set MINIMAX_BASE_URL)

Models:
    - MiniMax-M3.1-Flash — adaptive thinking with configurable effort [default]
    - MiniMax-M4         — adaptive thinking with configurable effort
    - MiniMax-M3         — adaptive thinking that can be disabled

Explicit saved/custom model IDs remain supported, including MiniMax-M2.7.

Thinking translation:
    MiniMax-M3 thinks adaptively by default and can also be told not to think;
    ``auto`` keeps the adaptive behaviour and ``off``/``none`` disable it.
    MiniMax-M2.7 always thinks and exposes no toggle, so it accepts ``auto``
    only — any explicit mode is rejected before an API call is made.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from repowise.core.providers.llm.base import ProviderModelOption
from repowise.core.providers.llm.openai_compat import OpenAICompatibleProvider
from repowise.core.providers.llm.specs import PROVIDER_SPECS
from repowise.core.rate_limiter import RateLimiter
from repowise.core.reasoning import ReasoningMode, normalize_reasoning

if TYPE_CHECKING:
    from repowise.core.generation.cost_tracker import CostTracker

_DEFAULT_MODEL = PROVIDER_SPECS["minimax"].default_model
_CURRENT_MODELS = PROVIDER_SPECS["minimax"].models
_EFFORTS: tuple[ReasoningMode, ...] = ("low", "medium", "high", "xhigh", "max")
# Global endpoint. The CN deployment lives at https://api.minimaxi.com/v1 and is
# selected by setting MINIMAX_BASE_URL (or passing base_url=), so one provider
# serves both regions without a second code path.
_DEFAULT_BASE_URL = "https://api.minimax.io/v1"

# Explicit reasoning modes beyond ``auto`` that each model family understands.
# M3 lists adaptive+disabled thinking, so it takes the disable intents on top of
# the adaptive default that ``auto`` preserves. M2.7 thinks always-on with no
# toggle, so it takes ``auto`` only and returns an empty explicit set.
_M3_DISABLE_MODES: tuple[ReasoningMode, ...] = ("off", "none")


def _minimax_model_leaf(model: str) -> str:
    """Strip a routing prefix so ``vendor/MiniMax-M3`` matches ``MiniMax-M3``."""
    return model.rsplit("/", 1)[-1]


def _is_always_on_thinking_model(model: str) -> bool:
    """True for the always-on-thinking family (MiniMax-M2.7)."""
    return _minimax_model_leaf(model).casefold().startswith("minimax-m2.7")


def _supports_effort(model: str) -> bool:
    return _minimax_model_leaf(model).casefold() in {"minimax-m3.1-flash", "minimax-m4"}


def _is_adaptive_thinking_model(model: str) -> bool:
    """True for MiniMax-M3, whose adaptive thinking can be disabled."""
    return _minimax_model_leaf(model).casefold() == "minimax-m3"


def _minimax_supported_reasoning_modes(model: str) -> tuple[ReasoningMode, ...]:
    """Explicit reasoning modes (excluding ``auto``) a model can be told to use."""
    if _supports_effort(model):
        return _EFFORTS
    if _is_adaptive_thinking_model(model):
        return _M3_DISABLE_MODES
    # Always-on models (M2.7) and any undiscovered id expose no explicit toggle.
    return ()


def _minimax_reasoning_kwargs(model: str, reasoning: ReasoningMode) -> dict[str, Any]:
    """Translate a reasoning intent into MiniMax request kwargs.

    ``auto`` sends nothing: M3 keeps its adaptive default and M2.7 stays
    always-on. ``off``/``none`` disable thinking, which only M3 accepts —
    :func:`~repowise.core.providers.llm.base.ensure_reasoning_supported` rejects it for the
    always-on family by the time this runs.
    """
    mode = normalize_reasoning(reasoning)
    if _supports_effort(model) and mode in _EFFORTS:
        return {"reasoning_effort": mode}
    if mode in ("off", "none"):
        return {"extra_body": {"thinking": {"type": "disabled"}}}
    return {}


def _minimax_temperature(temperature: float) -> float:
    """Clamp to MiniMax's accepted ``(0.0, 1.0]`` range.

    The API rejects a temperature of 0 or above 1 with a 400 rather than
    clamping it, so a run started at repowise's own default (0.3) is fine but a
    caller passing 0.0 or 1.5 would fail every page. Clamping keeps the run
    alive with the nearest legal value.
    """
    if temperature <= 0.0:
        return 0.01
    if temperature > 1.0:
        return 1.0
    return temperature


def _minimax_model_options(
    api_key: str,
    base_url: str,
    fallback_model: str,
) -> tuple[ProviderModelOption, ...]:
    # Keep the ordinary catalog current even when discovery fails or returns
    # retired IDs. A configured legacy/custom model remains an explicit choice.
    models = {model.casefold(): model for model in _CURRENT_MODELS}
    models[fallback_model.casefold()] = fallback_model
    fallback = tuple(
        ProviderModelOption(
            model=model,
            label=model,
            reasoning_modes=("auto", *_minimax_supported_reasoning_modes(model)),
            recommended=model.casefold() == _DEFAULT_MODEL.casefold(),
        )
        for model in models.values()
    )
    try:
        import httpx

        response = httpx.get(
            f"{base_url.rstrip('/')}/models",
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=5.0,
        )
        response.raise_for_status()
        data = response.json().get("data", [])
    except Exception:
        return fallback

    if not isinstance(data, list):
        return fallback

    discovered = {
        raw["id"].casefold()
        for raw in data
        if isinstance(raw, dict) and isinstance(raw.get("id"), str)
    }
    options: list[ProviderModelOption] = []
    for model_id in models.values():
        reasoning_modes = ("auto", *_minimax_supported_reasoning_modes(model_id))
        if _supports_effort(model_id):
            notes = "adaptive thinking required; low through max effort"
        elif _is_always_on_thinking_model(model_id):
            notes = "thinks always-on"
        elif _is_adaptive_thinking_model(model_id):
            notes = "adaptive thinking; can be disabled"
        else:
            notes = ""
        options.append(
            ProviderModelOption(
                model=model_id,
                label=model_id,
                reasoning_modes=reasoning_modes,
                recommended=model_id.casefold() == _DEFAULT_MODEL.casefold(),
                source="api" if model_id.casefold() in discovered else "fallback",
                notes=notes,
            )
        )

    if not options:
        return fallback

    return tuple(options)


class MiniMaxProvider(OpenAICompatibleProvider):
    """MiniMax chat completions with family-specific reasoning and discovery."""

    provider_id = "minimax"
    api_key_env = "MINIMAX_API_KEY"
    base_url_env = "MINIMAX_BASE_URL"
    default_base_url = _DEFAULT_BASE_URL
    reasoning_detail = (
        "MiniMax-M4 and MiniMax-M3.1-Flash require adaptive thinking and support "
        "low through max effort. MiniMax-M3 can disable thinking, and MiniMax-M2.7 "
        "accepts auto only."
    )

    def __init__(
        self,
        api_key: str | None = None,
        model: str = _DEFAULT_MODEL,
        base_url: str | None = None,
        rate_limiter: RateLimiter | None = None,
        cost_tracker: CostTracker | None = None,
    ) -> None:
        super().__init__(api_key, model, base_url, rate_limiter, cost_tracker)

    def available_model_options(self) -> tuple[ProviderModelOption, ...]:
        return _minimax_model_options(self._api_key, self._base_url, self._model)

    def _explicit_reasoning_modes(self, model: str) -> tuple[ReasoningMode, ...]:
        return _minimax_supported_reasoning_modes(model)

    def _reasoning_kwargs(self, reasoning: ReasoningMode) -> dict[str, Any]:
        return _minimax_reasoning_kwargs(self._model, reasoning)

    def _completion_kwargs(
        self,
        messages: list[dict[str, Any]],
        max_tokens: int,
        temperature: float,
        reasoning: ReasoningMode,
    ) -> dict[str, Any]:
        return super()._completion_kwargs(
            messages, max_tokens, _minimax_temperature(temperature), reasoning
        )

    def _stream_kwargs(
        self, messages: list[dict[str, Any]], max_tokens: int, temperature: float
    ) -> dict[str, Any]:
        return super()._stream_kwargs(messages, max_tokens, _minimax_temperature(temperature))
