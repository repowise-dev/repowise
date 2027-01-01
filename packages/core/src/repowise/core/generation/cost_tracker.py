"""Runtime LLM cost tracking for repowise.

Tracks token usage and cost per session, and optionally persists rows to
the ``llm_costs`` table for historical reporting via ``repowise costs``.
"""

from __future__ import annotations

import contextlib
import hashlib
from collections.abc import Iterator
from datetime import date, datetime
from typing import Any

import structlog

from repowise.core.cost_estimator.pricing import dashed_claude_id
from repowise.core.providers.llm.specs import ZERO_COST_MODEL_PREFIXES

log = structlog.get_logger(__name__)

# ---------------------------------------------------------------------------
# Pricing table — USD per 1 million tokens
# ---------------------------------------------------------------------------

_PRICING: dict[str, dict[str, float]] = {
    # Anthropic — Opus tier $5/$25, Sonnet $3/$15, Haiku $1/$5 per 1M; the 5.x
    # Sonnets bill $2/$10 and Opus 5.5 and 5.6 $4/$20. The 5 and 4-x entries are the
    # models the session detector surfaces from current Claude Code transcripts.
    # Opus used to be listed at $15/$75 here, which is the Opus 3 rate and
    # overstated every Opus session by 3x.
    "claude-fable-5-1": {"input": 10.0, "output": 50.0},
    "claude-fable-5": {"input": 10.0, "output": 50.0},
    "claude-fable-5-2": {"input": 8.0, "output": 40.0},
    "claude-opus-5-6": {"input": 4.0, "output": 20.0},
    "claude-opus-5-5": {"input": 4.0, "output": 20.0},
    "claude-opus-5": {"input": 5.0, "output": 25.0},
    "claude-opus-4-8": {"input": 5.0, "output": 25.0},
    "claude-opus-4-7": {"input": 5.0, "output": 25.0},
    "claude-opus-4-6": {"input": 5.0, "output": 25.0},
    "claude-sonnet-5-6": {"input": 2.0, "output": 10.0},
    "claude-sonnet-5-5": {"input": 2.0, "output": 10.0},
    "claude-sonnet-5": {"input": 2.0, "output": 10.0},
    "claude-sonnet-4-6": {"input": 3.0, "output": 15.0},
    "claude-haiku-4-5": {"input": 1.0, "output": 5.0},
    # Prompts over 100K tokens bill at $0.50/$2.50; doc-page prompts stay under.
    "claude-haiku-5-5": {"input": 0.1, "output": 0.5},
    "claude-3-5-sonnet-20241022": {"input": 3.0, "output": 15.0},
    # OpenAI — GPT-5 family (the models Codex sessions report). Rates per 1M
    # input/output; verify against current OpenAI pricing before relying on
    # the dollar figure for billing.
    "gpt-5": {"input": 1.25, "output": 10.0},
    "gpt-5-codex": {"input": 1.25, "output": 10.0},
    "gpt-5-mini": {"input": 0.25, "output": 2.0},
    # Nano tier — $0.05/$0.40 per 1M. Without these keys the model name falls
    # through to ``_FALLBACK_PRICING`` (Sonnet $3/$15) and overstates a nano
    # indexing run ~40x.
    "gpt-5-nano": {"input": 0.05, "output": 0.40},
    "gpt-5.4-nano": {"input": 0.20, "output": 1.25},
    # Mandatory rather than cosmetic: `gpt-5.6-luna` contains neither "nano"
    # nor "mini", so without this row ``_family_pricing``'s gpt-5 branch prices
    # it at the flagship $2.50/$15 tier, 12.5x over on output, with no
    # unknown-model warning to notice it by.
    "gpt-5.6-luna": {"input": 0.20, "output": 1.20},
    # GPT-6 has no family fallback below, so an unlisted variant takes the
    # flat fallback and warns.
    "gpt-6-luna": {"input": 0.10, "output": 0.50},
    "gpt-6-sol": {"input": 2.0, "output": 10.0},
    "gpt-6.1-sol": {"input": 2.0, "output": 10.0},
    "gpt-6.2-sol": {"input": 2.0, "output": 10.0},
    "gpt-6.1-terra": {"input": 1.0, "output": 5.0},
    "gpt-6-astra": {"input": 10.0, "output": 50.0},
    "gpt-6.2-astra": {"input": 8.0, "output": 40.0},
    "gpt-6.3-astra": {"input": 8.0, "output": 40.0},
    "gpt-4o": {"input": 2.5, "output": 10.0},
    "gpt-4o-mini": {"input": 0.15, "output": 0.6},
    # Google Gemini
    "gemini-2.0-flash": {"input": 0.075, "output": 0.3},
    "gemini-2.5-flash": {"input": 0.30, "output": 2.50},
    "gemini-2.5-pro": {"input": 1.25, "output": 10.0},
    "gemini-1.5-flash": {"input": 0.075, "output": 0.30},
    "gemini-1.5-flash-lite": {"input": 0.075, "output": 0.30},
    "gemini-1.5-pro": {"input": 1.25, "output": 5.0},
    # Gemini preview / experimental models
    "gemini-3.1-flash-lite-preview": {"input": 0.25, "output": 1.50},
    "gemini-3-flash-preview": {"input": 0.50, "output": 3.00},
    "gemini-3.5-flash-lite": {"input": 0.30, "output": 2.50},
    # Standard rates; introductory prices run until year end.
    "gemini-3.8-flash": {"input": 1.50, "output": 7.50},
    "gemini-4-argon": {"input": 4.0, "output": 20.0},
    # DeepSeek — https://api-docs.deepseek.com/quick_start/pricing
    # Peak-hour rates; the legacy flash name bills as V4.1 Flash.
    "deepseek-flash": {"input": 0.30, "output": 1.20},
    "deepseek-v4-flash": {"input": 0.30, "output": 1.20},
    "deepseek-v4-pro": {"input": 0.55, "output": 2.19},
    "deepseek-chat": {"input": 0.27, "output": 1.10},
    "deepseek-reasoner": {"input": 0.55, "output": 2.19},
    # Kimi / Moonshot — https://platform.moonshot.cn/docs/pricing/chat
    "kimi-for-coding": {"input": 0.60, "output": 2.40},
    "kimi-k2.5": {"input": 0.60, "output": 2.40},
    "kimi-k2.6": {"input": 0.95, "output": 4.00},
    # Mistral — https://mistral.ai/pricing
    "mistral-large-latest": {"input": 0.5, "output": 1.5},
}

_FALLBACK_PRICING: dict[str, float] = {"input": 3.0, "output": 15.0}

#: Model-name prefixes that identify a locally-served model (Ollama, LM Studio,
#: llama.cpp, ...). Local inference has no per-token price, so anything under
#: these prefixes is valued at $0 — for both indexing spend and agent-savings
#: estimates. Prefix-based on purpose: a *hosted* ``meta-llama/*`` billed
#: through OpenRouter must never be mistaken for a free local run.
_LOCAL_MODEL_PREFIXES: tuple[str, ...] = (
    "ollama/",
    "ollama_chat/",
    "local/",
    "lmstudio/",
    "llamacpp/",
)

# Track which unknown models we've already warned about (per-process)
_warned_models: set[str] = set()


def is_local_model(model: str) -> bool:
    """True when *model* is served locally (or is the test ``mock`` model).

    Both the cost ledger and the savings estimate price these at $0: no dollars
    change hands per token. Covers Ollama/LM Studio/llama.cpp model strings and
    the agent-CLI passthrough prefixes (``codex_cli/``, ``claude_cli/``,
    ``opencode/``).
    """
    return (
        model == "mock"
        or model.startswith(_LOCAL_MODEL_PREFIXES)
        or model.startswith(ZERO_COST_MODEL_PREFIXES)
        # Bare Ollama tags carry no prefix — the default is plain `qwen3.5:4b`.
        # The trailing tag must not be a bare number: Bedrock addresses hosted
        # Anthropic models as `anthropic.claude-sonnet-4-5-20250929-v1:0`, and
        # reading that as local priced a Bedrock user's whole history at $0.00
        # while stamping it as measured — a fabricated rate, just a zero one,
        # and worse than `None` because it is indistinguishable from a real
        # local-model zero. Ollama size tags (`:8b`, `:latest`, `:q4_K_M`) are
        # never purely numeric, so the two shapes separate cleanly.
        or (":" in model and "/" not in model and not model.rsplit(":", 1)[1].isdigit())
    )


def billing_kind(model: str | None) -> str:
    """How a cost-ledger row was paid for: ``subscription``, ``local`` or ``metered``.

    The two zero-priced kinds split :func:`is_local_model`: an agent-CLI
    passthrough runs on the user's plan, anything else it matches runs on
    their own machine. Lets a report say why a row cost $0 instead of
    printing a zero that reads like free API usage.
    """
    if not model or not is_local_model(model):
        return "metered"
    return "subscription" if model.startswith(ZERO_COST_MODEL_PREFIXES) else "local"


#: Family-tier fallback, tried before the flat ``_FALLBACK_PRICING`` when a
#: model id isn't an exact ``_PRICING`` key. A dated or point-variant id — a
#: session transcript reporting ``claude-opus-4-8-20260514`` or a future
#: ``claude-opus-4-9`` — carries its *tier* unambiguously in the name prefix.
#: Matching the tier here stops an Opus coding session from being mispriced at
#: the Sonnet fallback rate, which would undercount the agent savings it earned
#: by ~5x. Ordered longest/most-specific prefix first.
_CLAUDE_FAMILY_PRICING: tuple[tuple[str, dict[str, float]], ...] = (
    ("claude-fable-5-1", {"input": 10.0, "output": 50.0}),
    ("claude-fable-5-2", {"input": 8.0, "output": 40.0}),
    ("claude-opus-5-6", {"input": 4.0, "output": 20.0}),
    ("claude-opus-5-5", {"input": 4.0, "output": 20.0}),
    ("claude-opus", {"input": 5.0, "output": 25.0}),
    ("claude-sonnet-5", {"input": 2.0, "output": 10.0}),
    ("claude-sonnet", {"input": 3.0, "output": 15.0}),
    ("claude-haiku", {"input": 1.0, "output": 5.0}),
)


def _family_pricing(model: str) -> dict[str, float] | None:
    """Tier pricing inferred from a model-name family prefix, or ``None``.

    Covers the Anthropic tiers by prefix and the GPT-5 tiers by the ``nano`` /
    ``mini`` qualifier, so a variant id the exact table misses still resolves to
    the right tier instead of the flat Sonnet-priced fallback.
    """
    for prefix, pricing in _CLAUDE_FAMILY_PRICING:
        if model.startswith(prefix):
            return pricing
    if model.startswith("gpt-5"):
        # Current-generation tier rates, matching cost_estimator/pricing.py. The
        # older gpt-5-nano / gpt-5-mini keep their own cheaper exact entries,
        # which win before this runs.
        if "nano" in model:
            return {"input": 0.20, "output": 1.25}
        if "mini" in model:
            return {"input": 0.75, "output": 4.50}
        return {"input": 2.50, "output": 15.0}
    return None


def _routed_model_leaf(model: str) -> str:
    """Strip a router's vendor segment: ``google/gemini-3.5-flash-lite`` -> the id.

    OpenRouter and LiteLLM address every model as ``vendor/model``, which matched
    nothing below and billed those runs at the flat Sonnet fallback — around 12x
    over for a flash-lite default. ``is_local_model`` is checked first, so the
    passthrough prefixes it owns (``ollama/``, ``codex_cli/`` …) never reach here.
    """
    return dashed_claude_id(model.rsplit("/", 1)[-1])


def resolve_model_pricing(model: str) -> dict[str, float] | None:
    """Pricing for *model*, or ``None`` when this table does not know it.

    The honest half of the lookup, and the one a caller that *records* a rate
    has to use. :func:`get_model_pricing` answers the same question but
    substitutes the default tier for a miss, and once that substitute has been
    written down it is indistinguishable from a measurement: a saving stamped
    $3/$15 reads as real whether the table knew the model or invented it.

    So anything that stores a rate asks here and stays unpriced on ``None``.
    Anything merely displaying a rough figure may still take the fallback.

    A local model is a real answer of zero, not a miss.
    """
    if is_local_model(model):
        return {"input": 0.0, "output": 0.0}
    model = dashed_claude_id(model)
    if model in _PRICING:
        return _PRICING[model]
    leaf = _routed_model_leaf(model)
    if leaf in _PRICING:
        return _PRICING[leaf]
    return _family_pricing(model) or _family_pricing(leaf)


def _get_pricing(model: str) -> dict[str, float]:
    """Return pricing for *model*, falling back and warning if unknown."""
    resolved = resolve_model_pricing(model)
    if resolved is not None:
        return resolved
    if model not in _warned_models:
        log.warning("cost_tracker.unknown_model", model=model, fallback=_FALLBACK_PRICING)
        _warned_models.add(model)
    return _FALLBACK_PRICING


def get_model_pricing(model: str) -> dict[str, float]:
    """Public pricing lookup — USD per 1M tokens, ``{"input": ..., "output": ...}``.

    Unknown models fall back to the default tier (with a one-time warning).
    Used outside generation (e.g. ``repowise saved``) to turn token counts
    into dollar estimates with the same table the cost ledger uses.

    Prefer :func:`resolve_model_pricing` when the rate will be *stored*: this
    one cannot tell the caller that the number it returned was invented.
    """
    return _get_pricing(model)


def pricing_table_version() -> str:
    """Stable identifier for the rate tables this module resolves against.

    Savings events snapshot the rate they were priced at so history is never
    repriced, and that snapshot is only auditable if it also records *which*
    table produced it. Derived from the table contents rather than declared as
    a constant: a hand-maintained version is one more thing to keep in sync,
    and it would go stale silently on exactly the edit that matters.
    """
    payload = repr(
        (
            sorted(_PRICING.items()),
            _CLAUDE_FAMILY_PRICING,
            sorted(_FALLBACK_PRICING.items()),
        )
    )
    return "pricing:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


# ---------------------------------------------------------------------------
# CostTracker
# ---------------------------------------------------------------------------


class CostTracker:
    """Tracks LLM token usage and cost for a session.

    Optionally persists each call to the ``llm_costs`` table when a
    *session_factory* (async SQLAlchemy sessionmaker) is supplied.

    Parameters
    ----------
    session_factory:
        Async SQLAlchemy sessionmaker. When ``None``, only in-memory
        tracking is performed.
    repo_id:
        Repository primary key to associate with persisted rows.
    buffered:
        When ``True``, ``record()`` accumulates rows in memory instead of
        writing each one immediately; the caller persists them in a single
        transaction via :meth:`flush` once heavy DB work is done. This keeps
        cost writes out of the doc-generation window, where a per-call
        ``INSERT`` opened on a *second* engine loses WAL's single-writer race
        against the generation writer and stalls for the full ``busy_timeout``
        (issue #326). Defaults to ``False`` so existing callers that rely on
        immediate persistence are unaffected; the CLI opts in.
    """

    def __init__(
        self,
        session_factory: Any | None = None,
        repo_id: str | None = None,
        *,
        buffered: bool = False,
    ) -> None:
        self._session_factory = session_factory
        self._repo_id = repo_id
        self._session_cost: float = 0.0
        self._session_tokens: int = 0
        self._unpriced_calls: int = 0
        self._buffered = buffered
        # Pending rows when buffered; flushed in one transaction by ``flush``.
        self._pending: list[dict[str, Any]] = []
        # Operation label attached to rows recorded right now. Providers read
        # this at ``record()`` time instead of hardcoding ``"doc_generation"``,
        # so a caller can scope a distinct phase (e.g. decision extraction) via
        # ``record_as`` and have it show up as its own bucket on the Costs page.
        self._operation = "doc_generation"

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def session_cost(self) -> float:
        """Cumulative USD cost for this tracker instance."""
        return self._session_cost

    @property
    def session_tokens(self) -> int:
        """Cumulative tokens (input + output) for this tracker instance."""
        return self._session_tokens

    @property
    def unpriced_calls(self) -> int:
        """Number of calls recorded in this session whose model had no known price."""
        return self._unpriced_calls

    @property
    def has_unknown_pricing(self) -> bool:
        """True when at least one recorded call had no known model price."""
        return self._unpriced_calls > 0

    @property
    def operation(self) -> str:
        """Operation label rows are currently recorded under.

        Defaults to ``"doc_generation"``; a caller narrows it for a bounded
        window with :meth:`record_as`.
        """
        return self._operation

    @contextlib.contextmanager
    def record_as(self, operation: str) -> Iterator[None]:
        """Label every LLM call recorded inside this block as *operation*.

        Restores the previous label on exit. Relies on the pipeline running
        distinct LLM phases sequentially (decision extraction then page
        regeneration, not interleaved on one tracker), so the label read at
        ``record()`` time is the intended one.
        """
        prev = self._operation
        self._operation = operation
        try:
            yield
        finally:
            self._operation = prev

    # ------------------------------------------------------------------
    # Recording
    # ------------------------------------------------------------------

    async def record(
        self,
        model: str,
        input_tokens: int,
        output_tokens: int,
        operation: str,
        file_path: str | None = None,
    ) -> float:
        """Record a single LLM call and return its cost in USD.

        Parameters
        ----------
        model:
            Model identifier, e.g. ``"claude-sonnet-4-6"``.
        input_tokens:
            Number of input/prompt tokens consumed.
        output_tokens:
            Number of output/completion tokens consumed.
        operation:
            Logical operation label, e.g. ``"doc_generation"`` or
            ``"embedding"``.
        file_path:
            Source file being processed, if available.

        Returns
        -------
        float
            Cost in USD for this call.
        """
        pricing = resolve_model_pricing(model)
        if pricing is None:
            if model not in _warned_models:
                log.warning("cost_tracker.unknown_model", model=model)
                _warned_models.add(model)
            cost = 0.0
            pricing_known = False
            self._unpriced_calls += 1
        else:
            cost = (input_tokens * pricing["input"] + output_tokens * pricing["output"]) / 1_000_000
            pricing_known = True

        self._session_cost += cost
        self._session_tokens += input_tokens + output_tokens

        log.debug(
            "cost_tracker.record",
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=cost,
            pricing_known=pricing_known,
            operation=operation,
            file_path=file_path,
        )

        if self._session_factory is not None and self._repo_id is not None:
            row = {
                "model": model,
                "operation": operation,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "cost_usd": cost,
                "pricing_known": pricing_known,
                "file_path": file_path,
            }
            if self._buffered:
                # Defer the write — flushed in one transaction later, outside the
                # contended generation window (issue #326).
                self._pending.append(row)
            else:
                await self._persist_rows([row])

        return cost

    async def flush(self) -> int:
        """Persist any buffered cost rows in a single transaction.

        Best-effort: a contended or failed flush drops the buffered rows (cost
        telemetry is non-critical) rather than raising into the caller. Safe to
        call on an in-memory or non-buffered tracker — it is then a no-op.
        Returns the number of rows persisted.
        """
        if not self._pending:
            return 0
        rows = self._pending
        self._pending = []
        return await self._persist_rows(rows)

    async def _persist_rows(self, rows: list[dict[str, Any]]) -> int:
        """Write *rows* to the ``llm_costs`` table. Best-effort.

        Returns the number of rows written (0 if the write was dropped on
        contention or error). A single transaction is used so a buffered flush
        of hundreds of rows takes one write-lock acquisition, not one per row.
        """
        if self._session_factory is None or self._repo_id is None or not rows:
            return 0
        try:
            from repowise.core.persistence import get_session
            from repowise.core.persistence.models import LlmCost

            async with get_session(self._session_factory) as session:
                session.add_all(
                    [
                        LlmCost(
                            repository_id=self._repo_id,
                            model=r["model"],
                            operation=r["operation"],
                            input_tokens=r["input_tokens"],
                            output_tokens=r["output_tokens"],
                            cost_usd=r["cost_usd"],
                            pricing_known=r.get("pricing_known", True),
                            file_path=r["file_path"],
                        )
                        for r in rows
                    ]
                )
                await session.commit()
            return len(rows)
        except Exception as exc:
            log.warning("cost_tracker.persist_failed", error=str(exc), dropped=len(rows))
            return 0

    # ------------------------------------------------------------------
    # Querying
    # ------------------------------------------------------------------

    async def totals(
        self,
        since: datetime | None = None,
        group_by: str = "operation",
    ) -> list[dict]:
        """Query aggregate cost totals from the database.

        Parameters
        ----------
        since:
            Only include rows whose ``ts`` is on or after this datetime.
        group_by:
            Grouping dimension: ``"operation"``, ``"model"``, or ``"day"``.

        Returns
        -------
        list[dict]
            Each dict has keys: ``group``, ``calls``, ``input_tokens``,
            ``output_tokens``, ``cost_usd``.
        """
        if self._session_factory is None or self._repo_id is None:
            return []

        try:
            import sqlalchemy as sa

            from repowise.core.persistence import get_session
            from repowise.core.persistence.models import LlmCost

            async with get_session(self._session_factory) as session:
                if group_by == "model":
                    group_col = LlmCost.model
                elif group_by == "day":
                    timestamp = LlmCost.ts
                    # PostgreSQL's date(timestamptz) uses the session time zone.
                    if session.get_bind().dialect.name == "postgresql":
                        timestamp = sa.func.timezone("UTC", timestamp)
                    group_col = sa.func.date(timestamp, type_=sa.Date)
                else:
                    group_col = LlmCost.operation

                stmt = (
                    sa.select(
                        group_col.label("group"),
                        sa.func.count().label("calls"),
                        sa.func.sum(LlmCost.input_tokens).label("input_tokens"),
                        sa.func.sum(LlmCost.output_tokens).label("output_tokens"),
                        sa.func.sum(LlmCost.cost_usd).label("cost_usd"),
                        sa.func.sum(
                            sa.case((LlmCost.pricing_known.is_(False), 1), else_=0)
                        ).label("unpriced_calls"),
                    )
                    .where(LlmCost.repository_id == self._repo_id)
                    .group_by(group_col)
                    .order_by(sa.func.sum(LlmCost.cost_usd).desc())
                )

                if since is not None:
                    stmt = stmt.where(LlmCost.ts >= since)

                result = await session.execute(stmt)
                rows = result.fetchall()

            return [
                {
                    "group": row.group.isoformat() if isinstance(row.group, date) else row.group,
                    "calls": row.calls,
                    "input_tokens": row.input_tokens or 0,
                    "output_tokens": row.output_tokens or 0,
                    "cost_usd": row.cost_usd or 0.0,
                    "unpriced_calls": int(row.unpriced_calls or 0),
                }
                for row in rows
            ]
        except Exception as exc:
            log.warning("cost_tracker.totals_failed", error=str(exc))
            return []
