"""Base provider interface and response types for repowise's LLM abstraction layer.

repowise is model-agnostic by design. Any LLM — cloud or local — that implements
BaseProvider can be used for documentation generation without changing any other code.

Adding a new provider:
    1. Create a new module in this package (e.g., providers/my_provider.py)
    2. Subclass BaseProvider and implement generate(), provider_name, model_name
    3. Register it in registry.py (or call register_provider() at runtime)
    4. Add tests in tests/providers/
    See CONTRIBUTING.md for a step-by-step walkthrough.
"""

from __future__ import annotations

import contextlib
import functools
import json
import time
import weakref
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol, TypeVar, runtime_checkable

from tenacity import retry

from repowise.core.providers.llm.specs import PROVIDER_SPECS
from repowise.core.reasoning import ReasoningMode, normalize_reasoning
from repowise.core.redaction import redact_secrets

if TYPE_CHECKING:
    from repowise.core.rate_limiter import RateLimiter

_T = TypeVar("_T")
CacheSegment = Literal["system", "user_prefix"]
ModelOptionSource = Literal["api", "local", "fallback"]


# ---------------------------------------------------------------------------
# Temperature compatibility
#
# Reasoning-era models reject any explicit ``temperature`` with a 400 rather
# than clamping it. The set grows with every model release and a router like
# OpenRouter can serve any vendor's, so a static list alone goes stale and
# breaks a run. Two layers instead: skip the parameter for families already
# known to reject it, and learn the rest at runtime from the first rejection
# so only one page pays for it.
# ---------------------------------------------------------------------------

_FIXED_TEMPERATURE_PREFIXES = (
    # OpenAI reasoning era
    "gpt-5",
    "gpt-6",
    "o1",
    "o3",
    "o4",
    # Anthropic dropped the sampling parameters with Opus 4.7
    "claude-opus-4-7",
    "claude-opus-4-8",
    "claude-opus-5",
    "claude-sonnet-5",
    "claude-haiku-5",
    "claude-fable-5",
    "claude-mythos-5",
)

_TEMPERATURE_REJECTION_MARKERS = (
    "temperature",
    "unsupported_value",
    "unsupported parameter",
    "sampling parameter",
)

#: Models observed rejecting ``temperature`` this process. Populated by
#: :func:`remember_temperature_rejection`; never persisted, since it is a
#: latency optimization and a stale entry would silently drop the setting.
_LEARNED_FIXED_TEMPERATURE: set[str] = set()


def model_leaf(model: str) -> str:
    """Strip a routing prefix (``google/gemini-3.5-flash-lite``) and lowercase."""
    return model.lower().rsplit("/", 1)[-1].removeprefix("anthropic.")


def accepts_temperature(model: str) -> bool:
    """False when *model* is known or has been observed to reject temperature."""
    leaf = model_leaf(model)
    if leaf in _LEARNED_FIXED_TEMPERATURE:
        return False
    return not leaf.startswith(_FIXED_TEMPERATURE_PREFIXES)


def temperature_kwargs(model: str, temperature: float) -> dict[str, float]:
    """Return ``{"temperature": ...}``, or ``{}`` when *model* would reject it."""
    return {"temperature": temperature} if accepts_temperature(model) else {}


def is_temperature_rejection(exc: Exception) -> bool:
    """True when *exc* looks like a 400 specifically about ``temperature``.

    Deliberately generous: a false positive costs one retry without the
    parameter, while a false negative fails the whole generation run.
    """
    status = getattr(exc, "status_code", None) or getattr(exc, "status", None)
    if status is not None and status != 400:
        return False
    message = str(exc).lower()
    return any(marker in message for marker in _TEMPERATURE_REJECTION_MARKERS)


def remember_temperature_rejection(model: str) -> None:
    """Record that *model* rejects temperature, so later calls skip it."""
    _LEARNED_FIXED_TEMPERATURE.add(model_leaf(model))


def normalize_stop_reason(reason: object) -> tuple[str | None, str | None]:
    """Return ``(normalized, provider-native)`` completion stop reasons.

    Non-streaming adapters use the same neutral values as ``ChatStreamEvent``.
    Unknown provider values are retained verbatim so failures remain
    diagnosable without teaching the provider-neutral layer every vendor enum.
    """
    if reason is None:
        return None, None

    raw_reason = reason if isinstance(reason, str) else getattr(reason, "value", None)
    if not isinstance(raw_reason, str) or not raw_reason.strip():
        return None, None

    provider_stop_reason = raw_reason.strip()
    normalized_key = provider_stop_reason.lower()
    aliases = {
        "stop": "end_turn",
        "end_turn": "end_turn",
        "stop_sequence": "end_turn",
        "length": "max_tokens",
        "max_tokens": "max_tokens",
        "tool_calls": "tool_use",
        "function_call": "tool_use",
        "tool_use": "tool_use",
    }
    return aliases.get(normalized_key), provider_stop_reason


@dataclass(frozen=True)
class ProviderModelOption:
    """A model choice exposed by a provider for interactive configuration."""

    model: str
    label: str | None = None
    reasoning_modes: tuple[ReasoningMode, ...] = ("auto",)
    recommended: bool = False
    source: ModelOptionSource = "fallback"
    notes: str = ""


def fallback_model_option(
    model: str,
    *,
    label: str | None = None,
    reasoning_modes: tuple[ReasoningMode, ...] = ("auto",),
    notes: str = "model list unavailable; using configured model",
) -> ProviderModelOption:
    """Return the single fallback option used when live discovery fails."""

    return ProviderModelOption(
        model=model,
        label=label or model,
        reasoning_modes=reasoning_modes,
        recommended=True,
        source="fallback",
        notes=notes,
    )


@dataclass(frozen=True)
class CacheHint:
    """Caller-provided hint that a prompt segment is reusable across calls.

    Providers that support server-side prompt caching (Anthropic) use these
    hints to mark cache breakpoints. Providers without an explicit caching
    primitive (OpenAI auto-caches stable prefixes, Ollama is local) ignore
    them — the contract is advisory, never required.

    Attributes:
        segment: Which part of the prompt the hint applies to.
                 - ``system``: the system_prompt argument.
                 - ``user_prefix``: a leading portion of the user_prompt;
                   ``prefix_chars`` specifies how many chars are stable.
        prefix_chars: For ``user_prefix`` hints, the number of leading
                      characters that are reusable. Ignored for ``system``.
    """

    segment: CacheSegment
    prefix_chars: int = 0


@dataclass
class GeneratedResponse:
    """Unified response shape returned by every provider.

    All token counts use the provider's own counting method. For cross-provider
    cost comparison, use the cost_usd fields in GenerationJob (computed from
    known per-token prices), not raw token counts.

    Attributes:
        content:       The generated text content (markdown).
        input_tokens:  Tokens consumed by the prompt (system + user).
        output_tokens: Tokens produced in the response.
        cached_tokens: Tokens served from the provider's prompt cache (if any).
                       Normalised across providers by the adapter.
        usage:         Provider-specific usage dict (stored as-is for auditing).
        stop_reason:   Provider-neutral completion reason. Uses the same values
                       as streaming chat (notably ``end_turn``, ``max_tokens``,
                       and ``tool_use``).
        provider_stop_reason:
                       Provider-native completion reason retained for diagnosis.
    """

    content: str
    input_tokens: int
    output_tokens: int
    cached_tokens: int = 0
    usage: dict[str, Any] = field(default_factory=dict)
    stop_reason: str | None = None
    provider_stop_reason: str | None = None

    @property
    def total_tokens(self) -> int:
        """Total tokens consumed (input + output, excluding cache hits)."""
        return self.input_tokens + self.output_tokens


#: Window a local model is run with when nothing names one. On qwen3.5:4b a
#: 16k window held 3.5 GB against 4.1 GB at 32k and 5.0 GB at 64k, and a page
#: prompt cut to fit it still read as a whole page; on a CPU, prompt
#: evaluation time grows with every token kept.
LOCAL_CONTEXT_WINDOW = 16_384

#: The key sent to a local OpenAI-compatible server (LM Studio, vLLM, Ollama)
#: when none is set. They ignore it; the SDK refuses an empty one. Kept here,
#: not in the OpenAI provider, so code that only needs the constant does not
#: import the openai SDK.
LOCAL_SERVER_API_KEY = "not-needed"


class BaseProvider(ABC):
    """Abstract base class that all LLM providers must implement.

    repowise is model-agnostic. Any LLM that implements this interface
    can be used for documentation generation. The rate limiter is injected
    at construction time and called transparently inside generate().

    Implementors must:
    - Be async (generate() must be a coroutine)
    - Return GeneratedResponse with correct token counts
    - Raise ProviderError on non-recoverable API errors
    - Raise RateLimitError on 429 responses after retries are exhausted
    """

    # Wall-clock ceiling for ONE user-facing generate(), where somebody is
    # waiting on the answer. Providers slower than a remote API must raise it:
    # too low is not a slow answer, it is no answer, because the caller cancels
    # mid-flight (#1119, where every codex_cli synthesis died at a flat 30s).
    #
    # 60s, not 30s: a remote API answered a question-shaped prompt in 4.8-8.7s
    # across the only latency profile we have (n=6, one provider), which is too
    # thin a sample to price a hard ceiling off, and a reasoning model behind
    # the same API blows straight through 30s. 60s still sits under the tool
    # timeout every MCP client imposes, so the extra headroom costs nothing but
    # a longer wait on calls that were going to fail regardless.
    interactive_timeout_s: float = 60.0

    # True where ``auto`` already thinks least and ``low`` turns thinking on
    # (Ollama): :func:`light_reasoning` then keeps ``auto``.
    auto_reasoning_is_lightest: bool = False

    _rate_limiter: RateLimiter | None = None
    _account_hold: AccountHold

    async def _admit(self, max_tokens: int) -> None:
        """Wait for a slot, or raise at once while the account is refused."""
        self._account_hold.check()
        if self._rate_limiter:
            await self._rate_limiter.acquire(estimated_tokens=max_tokens)

    def __new__(cls, *args: Any, **kwargs: Any) -> BaseProvider:
        # Every provider is known to ``close_provider_clients``, so one that
        # gains a client later is closed without having to remember to register.
        provider = super().__new__(cls)
        provider._account_hold = AccountHold()
        _LIVE_PROVIDERS.add(provider)
        return provider

    async def aclose(self) -> None:  # noqa: B027 - an optional hook, not an abstract one
        """Release what this provider holds on the running event loop.

        A no-op for a provider with nothing loop-bound. One that owns a client
        closes or drops it and stays usable: the next call builds a new one
        (see ``SdkClientOwner``).
        """

    @abstractmethod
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
        """Generate a response from the LLM.

        Args:
            system_prompt: System-level instructions (role, output format, rules).
            user_prompt:   User-level content — typically a rendered Jinja2 template
                           containing the code context and documentation request.
            max_tokens:    Maximum tokens in the completion. Providers may enforce
                           lower limits; the provider should clip, not raise.
            temperature:   Sampling temperature. 0.0 is fully deterministic.
                           repowise uses 0.3 for consistent doc style.
            request_id:    Optional trace ID for logging and debugging.
            reasoning:     Provider-level reasoning intent. ``auto`` preserves
                           provider defaults; explicit modes are translated by
                           providers that support them.
            cache_hints:   Optional hints that one or more prompt segments are
                           reusable across calls. Providers with an explicit
                           caching primitive (Anthropic) use them; others
                           ignore them safely.

        Returns:
            GeneratedResponse with content and token usage.

        Raises:
            ProviderError:   On API errors after all retries are exhausted.
            RateLimitError:  If rate limits cannot be resolved (permanent 429).
        """
        ...

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """Short, stable identifier for this provider.

        Used in logs, database records, and config files.
        Examples: 'anthropic', 'openai', 'ollama', 'litellm', 'mock'.
        """
        ...

    @property
    @abstractmethod
    def model_name(self) -> str:
        """The specific model identifier being used.

        Examples: 'claude-sonnet-4-6', 'gpt-4o', 'llama3.2'.
        Stored on every generated page for attribution and reproducibility.
        """
        ...

    def supported_reasoning_modes(self) -> tuple[ReasoningMode, ...]:
        """Return reasoning modes supported by this provider/model.

        ``auto`` is always present because it means "preserve provider defaults".
        Providers with model-specific support should override this method and
        return the exact explicit modes they can translate before an API call.
        """

        return ("auto",)

    def context_window(self) -> int | None:
        """Tokens (prompt plus answer) this model runs with; None means no practical limit.

        Hosted models take far more than any page prompt, so the default is
        None and page material keeps its full budgets. A local model reports
        its window, and page material shrinks to fit it.
        """
        return None

    def available_model_options(self) -> tuple[ProviderModelOption, ...]:
        """Return model options available for interactive provider setup."""

        return (
            ProviderModelOption(
                model=self.model_name,
                label=self.model_name,
                reasoning_modes=self.supported_reasoning_modes(),
                recommended=True,
                source="fallback",
            ),
        )


# Every live provider. Weak, so a dropped provider is not kept alive to be closed.
_LIVE_PROVIDERS: weakref.WeakSet[BaseProvider] = weakref.WeakSet()


class SdkClientOwner:
    """Mixin for a provider whose ``_client`` is an ``AsyncAnthropic`` / ``AsyncOpenAI``.

    The SDK client pools connections on the event loop that opened them. The
    CLI runs one provider through several ``asyncio.run`` calls, and a
    connection left pooled when its loop closes can no longer be closed: the
    SDK's ``__del__`` then schedules ``aclose()`` on whichever loop is running
    and Python prints ``Task exception was never retrieved ... Event loop is
    closed`` (issue #2946). Closing once after the last step is too late for
    the same reason, so ``aclose`` runs at the end of every loop
    (``close_provider_clients``) and leaves a fresh client for the next one.
    """

    _client: Any
    _client_factory: Callable[[], Any]
    _owned_client: Any

    def _open_client(self, factory: Callable[[], Any]) -> None:
        self._client_factory = factory
        self._client = self._owned_client = factory()

    async def aclose(self) -> None:
        owned = self._owned_client
        fresh = self._client_factory()
        # A client somebody put there in our place (a test double) is theirs.
        if self._client is owned:
            self._client = fresh
        self._owned_client = fresh
        await owned.close()


async def close_provider_clients() -> None:
    """Have every live provider release what it holds on the running event loop.

    Called as an ``asyncio.run`` ends. A cleanup step must not turn a finished
    command into a failed one, so a client that will not close is skipped.
    """
    for provider in list(_LIVE_PROVIDERS):
        with contextlib.suppress(Exception):
            await provider.aclose()


class ProviderError(Exception):
    """Raised when a provider returns an unrecoverable error.

    Attributes:
        provider:    The provider that raised the error ('anthropic', etc.)
        status_code: HTTP status code if available (e.g., 500, 503).
    """

    def __init__(
        self,
        provider: str,
        message: str,
        status_code: int | None = None,
    ) -> None:
        self.provider = provider
        self.status_code = status_code
        # Vendors quote the key or the URL they were sent, and this text is stored and logged.
        super().__init__(f"[{provider}] {redact_secrets(message)}")


class RateLimitError(ProviderError):
    """Raised on a 429 response from the provider.

    This is a sub-class of ProviderError. Callers can catch either.
    Rate-limit 429s are *recoverable* — the shared retry policy
    (``provider_retry_*`` below) backs off patiently (respecting the
    provider's ``retry-after`` when known) before giving up.

    Attributes:
        retry_after: Seconds the provider asked us to wait before retrying,
                     parsed from the ``retry-after`` header (or provider
                     equivalent). ``None`` when the provider didn't say.
    """

    def __init__(
        self,
        provider: str,
        message: str,
        status_code: int | None = 429,
        retry_after: float | None = None,
    ) -> None:
        self.retry_after = retry_after
        super().__init__(provider, message, status_code=status_code)


class AccountRefusedError(RateLimitError):
    """The provider refuses the account: no credit left, or a spend limit reached.

    Vendors often answer this with the status of a rate limit, but no wait
    fixes it, so it is never retried (see ``provider_retry``).
    """

    def __init__(self, provider: str, detail: str, status_code: int | None = 429) -> None:
        self.detail = detail
        super().__init__(
            provider,
            f"The account is out of credit or over its usage limit, so calls stop here. {detail}",
            status_code=status_code,
        )


#: Seconds a refused account keeps later calls of the same provider from being
#: sent. Short, so a long-lived server works again soon after a top-up.
ACCOUNT_REFUSAL_HOLD_S = 60.0


class AccountHold:
    """A refused account, remembered for the calls that follow.

    A run makes hundreds of calls, and each would be refused the same way.
    """

    def __init__(self) -> None:
        self._refused: tuple[float, AccountRefusedError] | None = None

    def remember(self, refusal: AccountRefusedError) -> None:
        # A copy: the one that was raised keeps its traceback, and with it the request.
        copy = AccountRefusedError(refusal.provider, refusal.detail, refusal.status_code)
        self._refused = (time.monotonic(), copy)

    def check(self) -> None:
        """Raise while the account was refused less than the hold ago."""
        if self._refused is None:
            return
        refused_at, refusal = self._refused
        if time.monotonic() - refused_at < ACCOUNT_REFUSAL_HOLD_S:
            raise AccountRefusedError(refusal.provider, refusal.detail, refusal.status_code)


# ``None``: an error inside a stream, which carries no status.
_ACCOUNT_REFUSAL_STATUS = frozenset({None, 400, 403, 429})


def is_account_refusal(
    provider: str, text: str, status_code: int | None, retry_after: float | None = None
) -> bool:
    """Whether *provider* refuses the account itself, not the pace of the calls.

    Reads the vendor's own codes and phrases (``ProviderSpec.account_refusals``).
    An answer that names a wait, or that nobody listed, is not a refusal.
    """
    if retry_after is not None:
        return False
    text = text.lower()
    if status_code == 402:
        # OpenRouter asks for a smaller request this way; the next one may fit.
        return "fewer max_tokens" not in text
    spec = PROVIDER_SPECS.get(provider)
    if spec is None or status_code not in _ACCOUNT_REFUSAL_STATUS:
        return False
    return any(marker in text for marker in spec.account_refusals)


def parse_retry_after(headers: Any) -> float | None:
    """Best-effort parse of a ``retry-after`` header value in seconds.

    Accepts any mapping-like object with ``.get`` (httpx.Headers, dict).
    Returns ``None`` when absent or unparseable. HTTP-date form is ignored —
    providers we call send delta-seconds.
    """
    if headers is None:
        return None
    try:
        raw = headers.get("retry-after") or headers.get("Retry-After")
        if raw is None:
            return None
        seconds = float(raw)
        return seconds if 0 < seconds <= 600 else None
    except Exception:
        return None


def _retry_after_of(exc: BaseException) -> float | None:
    return parse_retry_after(getattr(getattr(exc, "response", None), "headers", None))


def _status_of(exc: BaseException) -> int | None:
    status = getattr(exc, "status_code", None)
    return status if isinstance(status, int) else None


def is_account_refusal_error(provider: str, exc: BaseException) -> bool:
    """:func:`is_account_refusal` for an SDK exception."""
    # The vendor's code may be missing from the text: an error inside a stream
    # keeps it in ``body``, and LiteLLM leaves it on the exception it wrapped.
    told = (exc, getattr(exc, "body", None), exc.__cause__ or exc.__context__)
    text = " ".join(str(part) for part in told if part)
    return is_account_refusal(provider, text, _status_of(exc), _retry_after_of(exc))


def rate_limit_error_from(provider: str, exc: BaseException) -> RateLimitError:
    """Wrap an SDK 429 exception, keeping the ``retry-after`` it carried."""
    if is_account_refusal_error(provider, exc):
        return AccountRefusedError(provider, str(exc))
    return RateLimitError(provider, str(exc), status_code=429, retry_after=_retry_after_of(exc))


def provider_error_from(
    provider: str, exc: BaseException, message: str | None = None
) -> ProviderError:
    """Wrap any other SDK exception, keeping the HTTP status it carried."""
    error = AccountRefusedError if is_account_refusal_error(provider, exc) else ProviderError
    return error(provider, message or str(exc), status_code=_status_of(exc))


@contextlib.contextmanager
def translate_sdk_errors(
    provider: str,
    *,
    rate_limit_error: type[BaseException],
    status_error: type[BaseException],
    api_error: type[BaseException] | None = None,
) -> Iterator[None]:
    """Re-raise a vendor SDK's errors as repowise provider errors.

    429s become ``RateLimitError`` with ``retry-after``; status errors keep
    their code; *api_error*, when given, wraps status-less errors too.
    """
    # An empty tuple makes the last ``except`` match nothing.
    wrapped_api_errors = (api_error,) if api_error is not None else ()
    try:
        yield
    except rate_limit_error as exc:
        raise rate_limit_error_from(provider, exc) from exc
    except status_error as exc:
        raise provider_error_from(provider, exc) from exc
    except wrapped_api_errors as exc:
        raise provider_error_from(provider, exc) from exc


async def record_generation_cost(
    tracker: Any,
    *,
    model: str,
    result: GeneratedResponse,
    operation: str | None = None,
) -> None:
    """Record one generation's token spend on *tracker*, if one is attached.

    Awaited inline: a detached task can outlive the event loop. Failures are
    suppressed so cost bookkeeping never fails a generation. *operation*
    defaults to the tracker's current one.
    """
    if tracker is None:
        return
    with contextlib.suppress(Exception):
        await tracker.record(
            model=model,
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            operation=tracker.operation if operation is None else operation,
            file_path=None,
        )


# ---------------------------------------------------------------------------
# Shared tenacity retry policy for all HTTP providers
#
# Philosophy: the client-side RateLimiter is only a flood guard with very
# generous defaults; the provider's own 429s are the real throttle signal.
# 429s therefore get a patient, retry-after-aware backoff (they resolve
# within the provider's rate window), while transient 5xx/network errors get
# a short exponential retry, and non-retryable 4xx (400/401/403/404/422)
# fail immediately instead of burning three pointless attempts.
# ---------------------------------------------------------------------------

_TRANSIENT_ATTEMPTS = 3  # 5xx / network / unknown errors
_RATE_LIMIT_ATTEMPTS = 6  # 429s — waits 2+4+8+16+30 ≈ one full rate window
_RATE_LIMIT_MAX_WAIT = 30.0  # per-attempt cap; cumulative covers the window
_NON_RETRYABLE_STATUS = frozenset({400, 401, 403, 404, 405, 413, 422})

# Multiplier applied to every computed wait. Production leaves this at 1.0;
# tests shrink it (e.g. 0.01) so persistent-429 retry paths stay fast without
# changing the retry shape. Read at call time, so monkeypatching works.
_WAIT_SCALE = 1.0


def _retry_exc(retry_state: Any) -> BaseException | None:
    outcome = retry_state.outcome
    return outcome.exception() if outcome is not None else None


def provider_should_retry(retry_state: Any) -> bool:
    """tenacity ``retry`` predicate: retry 429s and transient errors only."""
    exc = _retry_exc(retry_state)
    if not isinstance(exc, ProviderError) or isinstance(exc, AccountRefusedError):
        return False
    if isinstance(exc, RateLimitError):
        return True
    return exc.status_code not in _NON_RETRYABLE_STATUS


def provider_retry_stop(retry_state: Any) -> bool:
    """tenacity ``stop`` predicate: more attempts for 429s than for 5xx."""
    limit = (
        _RATE_LIMIT_ATTEMPTS
        if isinstance(_retry_exc(retry_state), RateLimitError)
        else _TRANSIENT_ATTEMPTS
    )
    return retry_state.attempt_number >= limit


def provider_retry_wait(retry_state: Any) -> float:
    """tenacity ``wait`` callable.

    429 with retry-after → honour it (+ jitter). 429 without → exponential
    jitter, per-attempt cap 30s, cumulatively covering a full per-minute rate
    window. Everything else → short exponential jitter (1-4s), matching the
    old policy.
    """
    import random

    exc = _retry_exc(retry_state)
    attempt = retry_state.attempt_number
    if isinstance(exc, RateLimitError):
        if exc.retry_after is not None:
            wait = min(exc.retry_after + random.uniform(0, 1), 65.0)
        else:
            wait = min(2.0**attempt + random.uniform(0, 1), _RATE_LIMIT_MAX_WAIT)
        return wait * _WAIT_SCALE
    return (min(2.0 ** (attempt - 1), 4.0) * random.uniform(0.5, 1.0) + 0.5) * _WAIT_SCALE


def provider_retry(call: Callable[..., Awaitable[_T]]) -> Callable[..., Awaitable[_T]]:
    """Retry a provider's request method, and remember a refused account."""

    @functools.wraps(call)
    async def attempt(self: BaseProvider, *args: Any, **kwargs: Any) -> _T:
        # Another call may have been refused while this one waited for its turn.
        self._account_hold.check()
        try:
            return await call(self, *args, **kwargs)
        except AccountRefusedError as exc:
            self._account_hold.remember(exc)
            raise

    return retry(
        retry=provider_should_retry,
        stop=provider_retry_stop,
        wait=provider_retry_wait,
        reraise=True,
    )(attempt)


def light_reasoning(provider: Any) -> ReasoningMode:
    """``low`` where the provider and model offer it, else ``auto``: for short
    prose calls that need no thinking. ``auto`` is accepted by every provider
    (:func:`ensure_reasoning_supported`), so the call never fails on the mode.
    A provider whose ``auto`` already thinks least keeps it."""
    if getattr(provider, "auto_reasoning_is_lightest", False):
        return "auto"
    try:
        modes = provider.supported_reasoning_modes()
    except Exception:  # a probe that cannot answer (a CLI not installed) keeps the default
        return "auto"
    return "low" if "low" in modes else "auto"


def ensure_reasoning_supported(
    provider: str,
    model: str,
    reasoning: ReasoningMode,
    supported_modes: tuple[ReasoningMode, ...] = (),
    *,
    detail: str | None = None,
) -> ReasoningMode:
    """Return normalized reasoning mode or fail before issuing an API call."""
    mode = normalize_reasoning(reasoning)
    if mode == "auto" or mode in supported_modes:
        return mode

    supported = ", ".join(dict.fromkeys(("auto", *supported_modes)))
    message = (
        f"reasoning={mode!r} is not supported by provider {provider!r} "
        f"for model {model!r}. Supported reasoning modes: {supported}."
    )
    if detail:
        message = f"{message} {detail}"
    raise ProviderError(provider, message)


# ---------------------------------------------------------------------------
# Chat streaming types and protocol (opt-in for providers that support it)
# ---------------------------------------------------------------------------


@dataclass
class ChatToolCall:
    """A tool call requested by the LLM during a chat turn."""

    id: str
    name: str
    arguments: dict[str, Any]


def parse_tool_arguments(raw: str) -> dict[str, Any]:
    """Decode a tool call's JSON arguments; empty or malformed JSON reads as ``{}``."""
    try:
        return json.loads(raw) if raw else {}
    except Exception:
        return {}


@dataclass
class ChatStreamEvent:
    """A single event yielded by stream_chat().

    The ``type`` field determines which other fields are populated:
    - ``text_delta``: incremental text token(s) in ``text``
    - ``tool_start``: a completed tool call block in ``tool_call``
    - ``tool_result``: tool execution result (from internal loops) in ``tool_call`` + ``tool_result_data``
    - ``usage``: the call's token counts in ``input_tokens`` / ``output_tokens``.
      At most one per ``stream_chat`` call, after ``stop``, and only when the
      SDK reported usage; no ``usage`` event means the counts are unknown.
    - ``stop``: end of generation (may follow tool_start if stop_reason is tool_use)
    - ``assistant_content``: the turn's provider-native blocks in ``content_blocks``,
      after ``stop``. The caller stores them on the assistant message as
      ``provider_content`` so the same provider can replay the turn verbatim
      (Anthropic thinking blocks must accompany their tool results).
    """

    type: str  # text_delta | tool_start | tool_result | usage | stop | assistant_content
    text: str | None = None
    tool_call: ChatToolCall | None = None
    tool_result_data: dict[str, Any] | None = None  # populated for tool_result events
    stop_reason: str | None = None  # end_turn | tool_use | max_tokens
    input_tokens: int = 0
    output_tokens: int = 0
    content_blocks: list[dict[str, Any]] | None = None  # populated for assistant_content


ToolExecutor = (
    Any  # Callable[[str, dict], Awaitable[dict]] — but kept as Any to avoid import cycles
)


@runtime_checkable
class ChatProvider(Protocol):
    """Optional protocol for providers that support streaming chat with tool use.

    Providers opt in by implementing stream_chat(). The existing BaseProvider
    and its generate() method remain completely untouched.

    Messages use OpenAI-format dicts. Each provider's stream_chat()
    converts to its native format internally.
    """

    @property
    def provider_name(self) -> str: ...

    @property
    def model_name(self) -> str: ...

    def stream_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        system_prompt: str,
        max_tokens: int = 8192,
        temperature: float = 0.7,
        request_id: str | None = None,
        tool_executor: ToolExecutor | None = None,
    ) -> AsyncIterator[ChatStreamEvent]:
        """Stream a multi-turn chat response with tool use support.

        Args:
            messages:       OpenAI-format message list (role + content + tool_calls).
            tools:          OpenAI-format tool definitions for function calling.
            system_prompt:  System instructions for the agent.
            max_tokens:     Max completion tokens.
            temperature:    Sampling temperature.
            request_id:     Optional trace ID.
            tool_executor:  Optional async callable(name, args) -> dict. If provided,
                            providers that need internal tool-call looping (e.g. Gemini
                            for thought_signature preservation) will execute tools
                            internally and yield tool_start/tool_result events. Providers
                            that don't need it (OpenAI, Anthropic) ignore this parameter
                            and let the caller handle the loop.

        Yields:
            ChatStreamEvent objects as tokens and tool calls arrive.
        """
        ...
