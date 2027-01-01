"""One record per built-in LLM provider, and the tables everyone else derives.

Facts about a provider (which env var holds its key, whether it runs in the
repo's directory, whether its models cost money, how hard to rate-limit it)
used to be spelled out again in every module that needed one: the registry,
the rate limiter, two pricing tables, the server catalog, the init picker,
doctor's install warnings. Each copy agreed with the others only by hand, and
several had already drifted. A :class:`ProviderSpec` holds them once; the old
tables (``KEYLESS_PROVIDERS``, ``PROVIDER_CATALOG`` and so on) are now
computed from :data:`PROVIDER_SPECS`, so a new provider is one record here.

The agent CLIs (``claude_cli``, ``codex_cli``, ``opencode``) are the one
place this registry meets the agent registry in
:mod:`repowise.core.agents.identity`: the spec names the agent slug in
``agent``, the identity names the provider back in ``indexing_provider``, and
a test holds the two links to each other. Executable, install and login facts
belong to the agent and live on the identity. ``agent`` being set is also how
a consumer tells "needs a local agent CLI on this machine" from a provider
that only needs network access.

Agent CLIs get no rate limiter (``rate_limit=None``). Each call is a
subprocess under the provider's own concurrency semaphore, and the account's
real ceiling is enforced by the CLI itself, so a client-side token bucket only
double-throttles them.

Declaration order is load-bearing: it is the server catalog's order, and the
server falls back to the first catalog provider that is usable without a key.
"""

from __future__ import annotations

from dataclasses import dataclass

from repowise.core.agents.identity import get_identity
from repowise.core.rate_limiter import RateLimitConfig


@dataclass(frozen=True, slots=True)
class ProviderSpec:
    """What the rest of repowise needs to know about one LLM provider."""

    name: str
    #: ``"module:Class"``, imported only when the provider is requested.
    impl: str
    #: Human label for catalogs (the server's settings list).
    label: str
    default_model: str
    #: Models a picker offers before asking the provider for its live list.
    models: tuple[str, ...] = ()
    api_key_envs: tuple[str, ...] = ()
    base_url_envs: tuple[str, ...] = ()
    #: Where the provider listens when no ``base_url_envs`` value is set, so a
    #: missing variable is fine as long as something answers here.
    default_base_url: str = ""
    #: The provider's own API hosts, which its key may go to over https even
    #: when a checkout's settings name the address.
    public_hosts: tuple[str, ...] = ()
    #: Credentials the SDK reads from the environment and sends beside the key.
    extra_credential_envs: tuple[str, ...] = ()
    #: Given no key, the SDK looks up the model vendor's own one in the environment.
    finds_vendor_keys: bool = False
    #: Runs with no API key: out-of-band login, a local model, or a proxy.
    keyless: bool = False
    #: Runs with no key when ``base_url`` is a local server (LM Studio, vLLM).
    keyless_on_loopback: bool = False
    #: Shells out with the repo as its working directory.
    needs_repo_cwd: bool = False
    #: Runs on this machine, so high concurrency can time out.
    local: bool = False
    #: The embedder a run on this provider uses when none was named, so it
    #: embeds through the same server instead of a hosted service guessed
    #: from an exported key. Empty: the usual key detection decides.
    local_embedder: str = ""
    #: Models named ``"<name>/..."`` cost nothing per token.
    zero_cost: bool = False
    #: Flood guard; ``None`` attaches no rate limiter.
    rate_limit: RateLimitConfig | None = None
    #: Package named when the provider's module fails to import.
    package: str = ""
    #: The ``repowise[<extra>]`` that ships ``package`` when it is not in the
    #: default install; :mod:`repowise.core.extras` knows how to add it.
    extra: str = ""
    #: Position in credential auto-detection; ``None`` never auto-detects.
    autodetect_rank: int | None = None
    #: The agent slug whose CLI this provider drives.
    agent: str | None = None
    #: Row in the init picker, whose first ready row is the default.
    #: ``None`` means flag-only: left out of the picker and the server catalog.
    picker_rank: int | None = None
    #: Short dim note beside the name in the init picker.
    note: str = ""
    #: Where to get a key (or the runtime) when the provider is not set up.
    signup_url: str = ""
    #: ``auto`` leaves a thinking model at its own default effort, so ``low``
    #: only trims thinking. Where this is False, ``low`` can switch thinking on
    #: for a model that does not think by default.
    low_effort_trims: bool = False
    #: A model's reasoning modes are known only after listing the models.
    lists_reasoning_modes: bool = False
    #: Lowercase codes or phrases by which the provider says the account has no
    #: credit left or reached its spend limit. Exact ones only: a listed answer
    #: is not retried, and Gemini words its per-minute quota much like billing.
    account_refusals: tuple[str, ...] = ()

    @property
    def module_path(self) -> str:
        return self.impl.partition(":")[0]

    @property
    def class_name(self) -> str:
        return self.impl.partition(":")[2]

    @property
    def required_envs(self) -> tuple[str, ...]:
        """The key, or for a keyless provider with an endpoint, the endpoint."""
        return self.api_key_envs or (self.base_url_envs if self.keyless else ())

    @property
    def setup_hint(self) -> str:
        """One line telling a user how to make this provider usable."""
        identity = get_identity(self.agent) if self.agent else None
        if identity is not None:
            return f"{identity.install_hint}, then: {identity.login_hint}"
        if not self.api_key_envs and self.signup_url:
            return self.signup_url
        if self.extra:
            from repowise.core.extras import plan_install

            return plan_install(self.extra).command
        return f"pip install {self.package}" if self.package else ""


_LLM = "repowise.core.providers.llm"

_ANTHROPIC_REFUSALS = (
    "enforced_spend_limit_reached",
    "credit balance is too low",
    "you have reached your specified api usage limits",
    "you have reached your specified workspace api usage limits",
)
_OPENAI_REFUSALS = (
    "insufficient_quota",
    "credit_balance_exhausted",
    "organization_spend_limit_exceeded",
    "project_spend_limit_exceeded",
    "api_key_spend_limit_exceeded",
    "organization_usage_limit_exceeded",
)
_GEMINI_REFUSALS = ("prepayment credits are depleted", "exceeded its monthly spending cap")
_KIMI_REFUSALS = ("exceeded_current_quota_error",)
# OpenRouter also answers 402 to one request too large for the balance; a smaller one may fit.
_OPENROUTER_REFUSALS = ("insufficient credits", "openrouter_key_limit")
_DEEPSEEK_REFUSALS = ("insufficient balance",)

# Rate limits are FLOOD GUARDS, not throttles. The provider's own 429s are the
# authoritative signal, and every provider retries them patiently (retry-after
# aware, see providers/llm/base.py). Values sit near each provider's published
# upper tiers (2026); low-tier accounts degrade through 429 backoff instead of
# everyone being pre-emptively slowed. Ollama is local and effectively
# unlimited, capped only to avoid OOM.
_SPECS: tuple[ProviderSpec, ...] = (
    ProviderSpec(
        name="gemini",
        low_effort_trims=True,
        lists_reasoning_modes=True,
        picker_rank=0,
        impl=f"{_LLM}.gemini:GeminiProvider",
        label="Google Gemini",
        default_model="gemini-3.5-flash-lite",
        models=("gemini-3.5-flash-lite", "gemini-4-argon", "gemini-3.8-flash"),
        api_key_envs=("GEMINI_API_KEY", "GOOGLE_API_KEY"),
        base_url_envs=("GEMINI_BASE_URL",),
        public_hosts=("generativelanguage.googleapis.com",),
        rate_limit=RateLimitConfig(requests_per_minute=1_000, tokens_per_minute=4_000_000),
        package="google-genai",
        autodetect_rank=4,
        note="recommended",
        signup_url="https://aistudio.google.com/apikey",
        account_refusals=_GEMINI_REFUSALS,
    ),
    ProviderSpec(
        name="anthropic",
        picker_rank=2,
        impl=f"{_LLM}.anthropic:AnthropicProvider",
        label="Anthropic",
        default_model="claude-haiku-5-5",
        models=("claude-haiku-5-5", "claude-sonnet-5-6", "claude-opus-5-6"),
        api_key_envs=("ANTHROPIC_API_KEY",),
        base_url_envs=("ANTHROPIC_BASE_URL",),
        public_hosts=("api.anthropic.com",),
        extra_credential_envs=("ANTHROPIC_AUTH_TOKEN",),
        rate_limit=RateLimitConfig(requests_per_minute=2_000, tokens_per_minute=1_600_000),
        package="anthropic",
        autodetect_rank=0,
        signup_url="https://console.anthropic.com/settings/keys",
        account_refusals=_ANTHROPIC_REFUSALS,
    ),
    ProviderSpec(
        name="openai",
        low_effort_trims=True,
        picker_rank=1,
        impl=f"{_LLM}.openai:OpenAIProvider",
        label="OpenAI",
        default_model="gpt-6-luna",
        models=("gpt-6-luna", "gpt-5.6-luna", "gpt-6.1-terra", "gpt-6-sol"),
        api_key_envs=("OPENAI_API_KEY",),
        base_url_envs=("OPENAI_BASE_URL",),
        public_hosts=("api.openai.com",),
        keyless_on_loopback=True,
        rate_limit=RateLimitConfig(requests_per_minute=5_000, tokens_per_minute=4_000_000),
        package="openai",
        autodetect_rank=1,
        signup_url="https://platform.openai.com/api-keys",
        account_refusals=_OPENAI_REFUSALS,
    ),
    ProviderSpec(
        name="openrouter",
        picker_rank=11,
        impl=f"{_LLM}.openrouter:OpenRouterProvider",
        label="OpenRouter",
        default_model="google/gemini-3.5-flash-lite",
        models=(
            "google/gemini-3.5-flash-lite",
            "openai/gpt-6-luna",
            "openai/gpt-5.6-luna",
            "google/gemini-3.8-flash",
        ),
        api_key_envs=("OPENROUTER_API_KEY",),
        rate_limit=RateLimitConfig(requests_per_minute=1_000, tokens_per_minute=2_000_000),
        package="openai",
        autodetect_rank=2,
        signup_url="https://openrouter.ai/keys",
        account_refusals=_OPENROUTER_REFUSALS,
    ),
    ProviderSpec(
        name="deepseek",
        picker_rank=3,
        impl=f"{_LLM}.deepseek:DeepSeekProvider",
        label="DeepSeek",
        default_model="deepseek-flash",
        models=("deepseek-flash", "deepseek-v4-pro"),
        api_key_envs=("DEEPSEEK_API_KEY",),
        base_url_envs=("DEEPSEEK_BASE_URL",),
        public_hosts=("api.deepseek.com",),
        rate_limit=RateLimitConfig(requests_per_minute=1_000, tokens_per_minute=5_000_000),
        package="openai",
        autodetect_rank=5,
        signup_url="https://platform.deepseek.com/api_keys",
        account_refusals=_DEEPSEEK_REFUSALS,
    ),
    ProviderSpec(
        name="kimi",
        low_effort_trims=True,
        picker_rank=4,
        impl=f"{_LLM}.kimi:KimiProvider",
        label="Kimi",
        default_model="kimi-for-coding",
        models=("kimi-for-coding", "kimi-for-coding-highspeed", "kimi-k2.6"),
        api_key_envs=("KIMI_API_KEY",),
        base_url_envs=("KIMI_BASE_URL",),
        public_hosts=("api.kimi.com", "api.moonshot.ai"),
        rate_limit=RateLimitConfig(requests_per_minute=1_000, tokens_per_minute=5_000_000),
        package="openai",
        autodetect_rank=6,
        signup_url="https://www.kimi.com/code/console",
        account_refusals=_KIMI_REFUSALS,
    ),
    ProviderSpec(
        name="edenai",
        low_effort_trims=True,
        picker_rank=5,
        impl=f"{_LLM}.edenai:EdenAIProvider",
        label="Eden AI",
        default_model="mistral/mistral-small-latest",
        models=(
            "mistral/mistral-small-latest",
            "openai/gpt-latest",
            "anthropic/claude-sonnet-latest",
            "vertex/gemini-flash-latest",
        ),
        api_key_envs=("EDENAI_API_KEY",),
        base_url_envs=("EDENAI_BASE_URL",),
        public_hosts=("api.edenai.run", "api.eu.edenai.run"),
        rate_limit=RateLimitConfig(requests_per_minute=1_000, tokens_per_minute=2_000_000),
        package="openai",
        # Last on purpose: an unrelated EDENAI_API_KEY in the environment must
        # not take over from a provider the user was already resolving to.
        autodetect_rank=7,
        signup_url="https://app.edenai.run/user/register",
    ),
    ProviderSpec(
        name="ollama",
        picker_rank=10,
        impl=f"{_LLM}.ollama:OllamaProvider",
        label="Ollama (Local)",
        default_model="qwen3.5:4b",
        models=("qwen3.5:4b", "qwen3.5:2b", "llama3.2", "qwen2.5-coder"),
        base_url_envs=("OLLAMA_BASE_URL",),
        default_base_url="http://localhost:11434",
        keyless=True,
        local=True,
        local_embedder="ollama",
        rate_limit=RateLimitConfig(requests_per_minute=1_000, tokens_per_minute=10_000_000),
        package="openai",
        autodetect_rank=3,
        note="runs on your machine, no key",
        signup_url="https://ollama.com/download",
    ),
    ProviderSpec(
        name="litellm",
        picker_rank=12,
        impl=f"{_LLM}.litellm:LiteLLMProvider",
        label="LiteLLM",
        default_model="groq/openai/gpt-oss-120b",
        models=("groq/openai/gpt-oss-120b",),
        api_key_envs=("LITELLM_API_KEY",),
        base_url_envs=("LITELLM_BASE_URL", "LITELLM_API_BASE"),
        finds_vendor_keys=True,
        keyless=True,
        rate_limit=RateLimitConfig(requests_per_minute=1_000, tokens_per_minute=2_000_000),
        package="litellm",
        extra="litellm",
        note="proxy in front of another provider",
        signup_url="https://docs.litellm.ai/docs/providers",
        account_refusals=(
            # It passes on what the vendor behind it answers.
            _ANTHROPIC_REFUSALS
            + _OPENAI_REFUSALS
            + _GEMINI_REFUSALS
            + _KIMI_REFUSALS
            + _OPENROUTER_REFUSALS
            + _DEEPSEEK_REFUSALS
        ),
    ),
    ProviderSpec(
        name="claude_cli",
        picker_rank=6,
        impl=f"{_LLM}.claude_cli:ClaudeCliProvider",
        label="Claude Code (Local CLI)",
        default_model="claude_cli/claude-haiku-5-5",
        models=(
            "claude_cli/claude-haiku-5-5",
            "claude_cli/claude-sonnet-5-6",
            "claude_cli/claude-opus-5-6",
        ),
        keyless=True,
        # Not needs_repo_cwd: it runs in a scratch dir so the repo's CLAUDE.md
        # stays out of every prompt (see claude_cli.py).
        local=True,
        zero_cost=True,
        agent="claude_code",
        note="uses your Claude Code login",
    ),
    ProviderSpec(
        name="codex_cli",
        picker_rank=7,
        impl=f"{_LLM}.codex_cli:CodexCliProvider",
        label="Codex (Local CLI)",
        default_model="codex_cli/default",
        # The live list comes from the authenticated codex catalog at runtime.
        models=("codex_cli/default",),
        keyless=True,
        needs_repo_cwd=True,
        local=True,
        zero_cost=True,
        agent="codex",
        note="uses your Codex CLI login",
    ),
    ProviderSpec(
        name="opencode",
        picker_rank=8,
        impl=f"{_LLM}.opencode:OpenCodeProvider",
        label="OpenCode (Local CLI)",
        default_model="opencode/default",
        models=(
            "opencode/default",
            "opencode/openai/gpt-6-luna",
            "opencode/deepseek/deepseek-v4-pro",
        ),
        keyless=True,
        needs_repo_cwd=True,
        local=True,
        zero_cost=True,
        agent="opencode",
        note="uses your opencode CLI setup",
    ),
    ProviderSpec(
        name="copilot_cli",
        picker_rank=9,
        impl=f"{_LLM}.copilot_cli:CopilotCliProvider",
        label="GitHub Copilot (Local CLI)",
        default_model="copilot_cli/default",
        models=("copilot_cli/default",),
        keyless=True,
        needs_repo_cwd=True,
        local=True,
        zero_cost=True,
        agent="copilot",
        note="uses your Copilot CLI login",
    ),
    ProviderSpec(
        name="mock",
        impl=f"{_LLM}.mock:MockProvider",
        label="Mock",
        default_model="mock",
        keyless=True,
    ),
)

PROVIDER_SPECS: dict[str, ProviderSpec] = {spec.name: spec for spec in _SPECS}

#: Model-name prefixes that cost nothing per token.
ZERO_COST_MODEL_PREFIXES: tuple[str, ...] = tuple(
    f"{spec.name}/" for spec in _SPECS if spec.zero_cost
)

#: Every value :func:`provider_kind` returns. Fixed labels, safe for telemetry.
PROVIDER_KINDS = frozenset({"none", "subscription_cli", "local", "api_key", "mock", "other"})


def provider_kind(provider_name: str | None) -> str:
    """How the named provider runs, as one fixed label from :data:`PROVIDER_KINDS`.

    An agent CLI login (``subscription_cli``) before ``local``, since those
    CLIs also run on this machine.
    """
    if not provider_name:
        return "none"
    spec = PROVIDER_SPECS.get(provider_name)
    if spec is None:
        return "other"
    if spec.agent:
        return "subscription_cli"
    if spec.name == "mock":
        return "mock"
    return "local" if spec.local else "api_key"
