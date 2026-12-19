"""Instrumentation middleware — measure & record per-tool MCP savings.

:func:`instrument` wraps a registered MCP tool so that every call, after the
tool produces its (already budget-trimmed) response, measures the delivered
token count, derives the counterfactual raw-exploration cost it replaced, and
records a ``mcp:<tool>`` row in the unified savings ledger. On the responses that
keep the full envelope (see ``_meta.full_meta``) it also stamps
``_meta.tokens_saved`` / ``_meta.replaced_tokens`` for transparency.

Two non-negotiables:

* **Byte-identical output.** The wrapped tool returns exactly what the tool
  returned, save for the optional additive ``_meta`` savings fields. The whole
  savings path is wrapped in a ``try`` that degrades to returning the untouched
  result on any failure.
* **Signature-preserving.** FastMCP introspects each tool's signature to build
  its input schema, so the wrapper copies ``functools.wraps`` metadata *and*
  the original ``__signature__`` — a bare ``*args, **kwargs`` wrapper would
  erase the tool's parameters from the MCP schema.

The counterfactual comes from one of two places, in order of trust:
  1. a value the tool *declared* via :func:`declare_replaced` (it held the exact
     artifact, e.g. ``get_symbol`` with the whole source file);
  2. otherwise the conservative estimator in :mod:`.counterfactual`.
"""

from __future__ import annotations

import functools
import inspect
import json
import logging
from collections.abc import Callable
from typing import Any

from repowise.core.mcp_latency import record_call
from repowise.server.mcp_server._meta import full_meta

from . import counterfactual, interaction
from .recorder import record_mcp_dead_end, record_mcp_saving

logger = logging.getLogger(__name__)

#: Coarse, non-identifying result fields worth reporting per tool call. All are
#: enums or booleans (confidence tier, retrieval quality, staleness) — never
#: query text, paths, or repo/symbol names. See the telemetry privacy contract.
#:
#: ``degraded`` names WHY a get_answer reply carries no synthesised prose (no
#: provider, versus a provider that failed), which is the difference between an
#: install working as designed and one that broke.
#:
#: ``response_chars`` / ``response_tokens`` size the delivered payload; plain
#: counts, never content, so a field before/after of payload size exists.
#:
#: ``checkout_borrowed`` replaces ``index_behind`` on a call from a worktree
#: that reads the main checkout's index: its branch differs from that index by
#: design, and counting it as lag would inflate a rate meant to say how often
#: ``repowise update`` is due.
_META_FLAGS = ("index_behind", "embedder_degraded", "checkout_borrowed")
_RESULT_ENUMS = ("confidence", "retrieval_quality", "grounding", "degraded")

#: Every property an ``mcp_tool_call`` event may carry. Anything else is
#: dropped before it is recorded, so a new field is a deliberate edit here.
MCP_TOOL_CALL_FIELDS = frozenset(
    {
        "tool",
        "status",
        "duration_ms",
        "client",
        "error_reason",
        "error_source",
        *_RESULT_ENUMS,
        *_META_FLAGS,
        "results_bucket",
        "response_chars",
        "response_tokens",
        "semantic_search",
        "cold_start",
        "index_mode",
        "provider_kind",
        "grade_reason",
        "synthesis_failure",
        "empty_result",
        "include",
        "why_mode",
        "why_results_bucket",
        "why_in_force_bucket",
        *(f"{stage}_ms" for stage in interaction.STAGES),
    }
)

#: Where each tool keeps the ``include`` values it accepts, read from the tool's
#: own constant so a value is reported by name as soon as the tool accepts it.
_INCLUDE_VOCABULARIES: dict[str, tuple[str, str]] = {
    "get_answer": ("tool_answer.projection", "_INCLUDES"),
    "get_change_risk": ("tool_change_risk.payload", "_INCLUDE_BLOCKS"),
    "get_context": ("tool_context.context", "_INCLUDE_BLOCKS"),
    "get_health": ("tool_health.request", "_KNOWN_INCLUDES"),
    "get_overview": ("tool_overview.tool", "_INCLUDE_BLOCKS"),
    "get_risk": ("tool_risk.get_risk", "_INCLUDE_BLOCKS"),
    "get_why": ("tool_why.tool", "_INCLUDE"),
}


def _include_vocabulary(tool: str) -> frozenset[str]:
    """The ``include`` values *tool* accepts; empty for a tool not listed."""
    import importlib

    where = _INCLUDE_VOCABULARIES.get(tool)
    if where is None:
        return frozenset()
    module = importlib.import_module(f"repowise.server.mcp_server.{where[0]}")
    return frozenset(getattr(module, where[1]))


def _include_facets(tool: str, include: Any) -> list[str] | None:
    """The facets a call asked for, each a known name or ``other``; never free text.

    ``None`` when the call passed no ``include``.
    """
    if isinstance(include, str):
        include = [include]
    if not isinstance(include, (list, tuple, set, frozenset)) or not include:
        return None
    # The vocabulary's own string is sent, never the caller's object.
    known = {name: name for name in _include_vocabulary(tool)}
    return sorted({known.get(v, "other") if isinstance(v, str) else "other" for v in include})


#: Tool calls started in this process; the first one is the cold start.
_calls_started = 0


def _search_empty(result: dict[str, Any]) -> bool:
    return result.get("results") == [] and not result.get("lines")


def _context_empty(result: dict[str, Any]) -> bool:
    targets = result.get("targets")
    if not isinstance(targets, dict) or not targets:
        return False
    return all(isinstance(card, dict) and card.get("error") for card in targets.values())


def _answer_empty(result: dict[str, Any]) -> bool:
    return not (
        result.get("answer") or result.get("symbol_bodies") or counterfactual._answer_paths(result)
    )


#: How each tool says it found nothing, for the tools that have a clear rule.
#: A tool missing here reports no ``empty_result`` rather than a guess.
_EMPTY_RULES: dict[str, Callable[[dict[str, Any]], bool]] = {
    "search_codebase": _search_empty,
    "get_context": _context_empty,
    "get_answer": _answer_empty,
    "get_why": counterfactual._why_served_nothing,
}


def _response_size(result: Any) -> tuple[int, int] | None:
    """Serialised size of *result* as ``(chars, tokens)``, or ``None`` if unknown.

    The response budget already stamps the compact serialised size on the way
    in, so read that and serialise only when no stamp is present.
    """
    try:
        from repowise.server.mcp_server._budget.budgeter import CHARS_PER_TOKEN

        stamped = None
        if isinstance(result, dict):
            meta = result.get("_meta")
            budget = meta.get("response_budget") if isinstance(meta, dict) else None
            stamped = budget.get("serialized_chars") if isinstance(budget, dict) else None
        if isinstance(stamped, int) and stamped > 0:
            chars = stamped
        else:
            chars = len(json.dumps(result, separators=(",", ":"), default=str))
    except Exception:
        return None
    return chars, chars // CHARS_PER_TOKEN


def _semantic_search_state() -> bool | None:
    """The install's vector-leg state, or ``None`` when it was never evaluated."""
    from repowise.server.mcp_server._meta import semantic_search_state

    return semantic_search_state()


def _index_mode() -> str | None:
    """Who wrote the served index's pages: ``none``, ``template``, ``model`` or ``mixed``.

    Read through the scope cache every response already uses, keyed on the
    state file's mtime, so this costs no parse on the steady path.
    """
    from repowise.core.index_scope import load_index_scope
    from repowise.server.mcp_server import _state

    live = interaction.current()
    root = (live.repo_root if live is not None else None) or _state.served_path()
    if not root:
        return None
    scope = load_index_scope(root)
    return scope.get("content_provenance") if scope else None


def _call_facts(tool: str, result: Any) -> dict[str, Any]:
    """What the call in flight noted on its way: provider, stages, error source, emptiness."""
    facts: dict[str, Any] = {}
    live = interaction.current()
    if live is not None:
        if live.error_source:
            facts["error_source"] = live.error_source
        if live.provider_kind:
            facts["provider_kind"] = live.provider_kind
        if live.grade_reason:
            facts["grade_reason"] = live.grade_reason
        if live.synthesis_failure:
            facts["synthesis_failure"] = live.synthesis_failure
        for stage, ms in live.stage_ms.items():
            facts[f"{stage}_ms"] = ms
        facts.update(_why_facts(live, result))
    if not isinstance(result, dict):
        return facts
    if result.get("degraded") == "no-llm-provider":
        facts["provider_kind"] = "none"
    rule = _EMPTY_RULES.get(tool)
    if rule is not None and not result.get("error"):
        facts["empty_result"] = bool(rule(result))
    return facts


#: Where a get_why reply serves decision rows: at the top (a question, or one
#: path with its background records and withdrawn ones), and on each target card.
_WHY_TOP_KEYS = ("decisions", "candidates", "history")
_WHY_ROW_KEYS = ("governing_decisions", "candidate_decisions")


def _why_facts(live: interaction.Interaction, result: Any) -> dict[str, str]:
    """get_why's call shape, decision rows served and decisions in force, each a range.

    Counts only, never which decisions. The dashboard serves counts, not rows,
    so it reports no row range.
    """
    if live.why_mode is None:
        return {}
    facts = {"why_mode": live.why_mode}
    if live.why_in_force is not None:
        facts["why_in_force_bucket"] = live.why_in_force
    if live.why_mode != "health" and isinstance(result, dict) and not result.get("error"):
        rows = _why_rows(result)
        facts["why_results_bucket"] = "0" if rows == 0 else "1-2" if rows <= 2 else "3+"
    return facts


def _why_rows(result: dict[str, Any]) -> int:
    cards = result.get("target_context")
    cards = [c for c in cards.values() if isinstance(c, dict)] if isinstance(cards, dict) else []
    top = sum(len(v) for k in _WHY_TOP_KEYS if isinstance(v := result.get(k), list))
    return top + sum(len(card.get(key) or []) for card in cards for key in _WHY_ROW_KEYS)


def _results_count_bucket(result: Any) -> str | None:
    """Bucket a search-shaped result count (never the results themselves)."""
    if not isinstance(result, dict):
        return None
    items = result.get("results")
    if not isinstance(items, list):
        return None
    n = len(items)
    if n == 0:
        return "0"
    if n <= 3:
        return "1-3"
    if n <= 10:
        return "4-10"
    return "10+"


def _client_label() -> str:
    """The host making this call, as one fixed label.

    The MCP ``clientInfo`` name, resolved through the agent registry, is the
    best evidence. Without it, the server's own environment is the fallback,
    and a stdio server is never a plain terminal, so that answer becomes
    ``unknown``.
    """
    from repowise.core.agents.identity import UNKNOWN_AGENT
    from repowise.core.platform.telemetry import detect_client

    live = interaction.current()
    if live is not None and live.agent != UNKNOWN_AGENT:
        return live.agent
    label = detect_client()
    return UNKNOWN_AGENT if label == "terminal" else label


def _error_reason() -> str:
    """Why the call in flight failed, from the note its error payload left.

    ``other`` for an in-band error whose site does not note a reason yet.
    """
    live = interaction.current()
    return (live.error_reason if live is not None else None) or "other"


def _result_flags(result: dict[str, Any]) -> dict[str, Any]:
    """The coarse enums a reply carries at the top level and booleans in its ``_meta``."""
    flags: dict[str, Any] = {}
    for key in _RESULT_ENUMS:
        value = result.get(key)
        if isinstance(value, str) and value:
            flags[key] = value
    meta = result.get("_meta")
    if isinstance(meta, dict):
        for key in _META_FLAGS:
            if isinstance(meta.get(key), bool):
                flags[key] = meta[key]
        if flags.get("checkout_borrowed") is True:
            flags.pop("index_behind", None)
    return flags


def _telemetry_properties(
    tool: str,
    result: Any,
    duration_ms: int,
    *,
    cold_start: bool | None = None,
    include: Any = None,
) -> dict[str, Any]:
    """Build the anonymous ``mcp_tool_call`` properties for *result*.

    Only coarse enums / booleans / bucketed counts / response size / stage
    timings / known ``include`` facet names, never user-identifying data, and
    only keys in :data:`MCP_TOOL_CALL_FIELDS`.
    """
    is_error = isinstance(result, dict) and bool(result.get("error"))
    props: dict[str, Any] = {
        "tool": tool,
        "status": "error" if is_error else "ok",
        "duration_ms": duration_ms,
        "client": _client_label(),
    }
    if is_error:
        props["error_reason"] = _error_reason()
    if isinstance(result, dict):
        props.update(_result_flags(result))
        bucket = _results_count_bucket(result)
        if bucket is not None:
            props["results_bucket"] = bucket
        size = _response_size(result)
        if size is not None:
            props["response_chars"], props["response_tokens"] = size
    # Read from server state rather than from the response. `embedder_degraded`
    # is False on a keyless install by design, so it only ever catches
    # misconfiguration and the larger keyless population - retrieval genuinely
    # full-text-only - was invisible. Taking it here keeps the caller's response
    # exactly as it was: this is a fact about the install, and the agent already
    # has everything it needs to see it.
    semantic_search = _semantic_search_state()
    if semantic_search is not None:
        props["semantic_search"] = semantic_search
    if cold_start is not None:
        props["cold_start"] = cold_start
    index_mode = _index_mode()
    if index_mode is not None:
        props["index_mode"] = index_mode
    try:
        facets = _include_facets(tool, include)
    except Exception:  # pragma: no cover - a missing vocabulary drops only this field
        logger.debug("mcp include facets failed for %s", tool, exc_info=True)
        facets = None
    if facets is not None:
        props["include"] = facets
    props.update(_call_facts(tool, result))
    return {key: value for key, value in props.items() if key in MCP_TOOL_CALL_FIELDS}


def _emit_telemetry(
    tool: str, result: Any, duration_ms: int, *, cold_start: bool, include: Any = None
) -> None:
    """Emit one anonymous ``mcp_tool_call`` event. Best-effort, never raises.

    This is the field-visibility counterpart to the local savings ledger: it
    tells us which tools agents actually reach for, at what confidence, and how
    often results come back stale/degraded — the adoption signal the local
    ledger can't aggregate across installs.
    """
    from repowise.core.platform import telemetry
    from repowise.server.mcp_server import _state

    if not _state.telemetry_allowed():
        return
    telemetry.record_event(
        "mcp_tool_call",
        _telemetry_properties(tool, result, duration_ms, cold_start=cold_start, include=include),
    )


#: ``_meta`` key a tool sets to declare its own counterfactual (see
#: :func:`declare_replaced`). The wrapper reads it and, on a lean envelope,
#: removes it, so it never reaches the agent.
_DECLARED_KEY = "replaced_tokens"


def declare_replaced(result: dict[str, Any], tokens: int) -> None:
    """Let a tool declare an exact counterfactual the estimator can't compute.

    Writes ``result["_meta"]["replaced_tokens"]``; the wrapper prefers this over
    the generic estimator. Used by tools that already hold the replaced artifact
    in memory (e.g. ``get_symbol`` knows the full file it sliced one symbol out
    of). Best-effort and additive — never raises, only mutates ``_meta``.
    """
    if not isinstance(result, dict) or not isinstance(tokens, int) or tokens <= 0:
        return
    meta = result.setdefault("_meta", {})
    if isinstance(meta, dict):
        meta[_DECLARED_KEY] = tokens


def _declared_tokens(tool: str, result: Any) -> int | None:
    """Return a tool-declared counterfactual from ``_meta``, if present."""
    if not isinstance(result, dict):
        return None
    meta = result.get("_meta")
    if not isinstance(meta, dict):
        return None
    value = meta.get(_DECLARED_KEY) if full_meta(tool) else meta.pop(_DECLARED_KEY, None)
    return value if isinstance(value, int) and value > 0 else None


def response_tokens(result: Any) -> int:
    """Tokens the agent actually received for *result*.

    Reads the budgeter's own compact serialization, which is the measurement
    the budget decisions were made against. The old helper here serialized with
    default separators instead, so the ledger's delivered size and the
    telemetry's response size disagreed for the same call, and the ledger's was
    systematically the larger of the two.
    """
    size = _response_size(result)
    return size[1] if size is not None else 0


def _observe_baseline(tool: str, result: Any) -> None:
    """Derive the counterfactual here, and write the legacy row as before.

    The counterfactual must be derived at this depth: the estimators read fields
    a later budget pass is free to drop — a search reply's
    ``results[].target_path``, a context reply's ``targets[].skeleton.full_tokens``
    — so computing it further out would silently fall to zero on exactly the
    large responses where it matters most. The number is carried on the
    interaction, and the canonical event is written outside every layer, once
    the delivered size is final.

    The legacy ``savings`` row is still written, and still measured here rather
    than at the end, because the costs endpoint, the overview headline and
    ``repowise saved`` all still read that table and move to the canonical
    report as their own change.

    One thing about it did change: delivered size now comes from
    :func:`response_tokens`, which reads the budgeter's compact serialization,
    where this used to serialize with default separators. Compact JSON is
    smaller, so the legacy row's ``distilled_tokens`` drops and its saving
    rises. That is a one-time step up in the published MCP figure. It is the
    right number -- the old one disagreed with the telemetry's size for the
    same call -- but it is a change, not a no-op.
    """
    declared = _declared_tokens(tool, result)
    replaced = (
        declared if declared is not None else counterfactual.replaced_tokens_for(tool, result)
    )
    live = interaction.current()
    if live is not None:
        live.observe_pre_budget(response_tokens(result))
        if replaced > 0:
            live.baseline_input_tokens = replaced

    if replaced <= 0:
        if isinstance(result, dict) and result.get("error"):
            from repowise.server.mcp_server import _state

            record_mcp_dead_end(_state.served_path(), tool, response_tokens(result))
        return

    delivered = response_tokens(result)
    from repowise.server.mcp_server import _state

    repo_root = _state.served_path()
    recorded = record_mcp_saving(repo_root, tool, replaced, delivered)
    if recorded and isinstance(result, dict) and full_meta(tool):
        meta = result.setdefault("_meta", {})
        if isinstance(meta, dict):
            # Stamped before the outer budget runs, so these bytes are budgeted
            # and counted. An agent-facing hint, not the ledger: the canonical
            # event's delivered size is measured after this.
            meta["replaced_tokens"] = replaced
            meta["tokens_saved"] = max(0, replaced - delivered)


def instrument(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap an async MCP tool *fn* to record its savings. Signature-preserving.

    Non-coroutine callables are returned unchanged — every OSS MCP tool is
    ``async``, and a sync tool has no measured-response hook here.
    """
    if not inspect.iscoroutinefunction(fn):
        return fn

    tool = getattr(fn, "__name__", "tool")
    try:
        signature: inspect.Signature | None = inspect.signature(fn)
    except (ValueError, TypeError):  # pragma: no cover - exotic callables
        signature = None

    def _asked_include(args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
        if signature is None or "include" not in signature.parameters:
            return None
        try:
            return signature.bind_partial(*args, **kwargs).arguments.get("include")
        except TypeError:
            return kwargs.get("include")

    @functools.wraps(fn)
    async def _wrapped(*args: Any, **kwargs: Any) -> Any:
        import time

        global _calls_started
        cold_start = _calls_started == 0
        _calls_started += 1
        _t0 = time.perf_counter()
        result = await fn(*args, **kwargs)
        duration_ms = int((time.perf_counter() - _t0) * 1000)
        try:
            _observe_baseline(tool, result)
        except Exception:  # pragma: no cover - defensive; savings never break a tool
            logger.debug("mcp savings instrumentation failed for %s", tool, exc_info=True)
        try:
            _emit_telemetry(
                tool,
                result,
                duration_ms,
                cold_start=cold_start,
                include=_asked_include(args, kwargs),
            )
        except Exception:  # pragma: no cover - defensive; telemetry never breaks a tool
            logger.debug("mcp telemetry emit failed for %s", tool, exc_info=True)
        try:
            from repowise.server.mcp_server import _state

            record_call(_state.served_path(), tool, duration_ms)
        except Exception:  # pragma: no cover - defensive; the latency log never breaks a tool
            logger.debug("mcp latency log failed for %s", tool, exc_info=True)
        try:
            from repowise.server.mcp_server._setup_refresh import schedule_setup_refresh

            schedule_setup_refresh(result)
        except Exception:  # the setup refresh never breaks a tool
            logger.debug("mcp setup refresh failed for %s", tool, exc_info=True)
        return result

    # Preserve the original signature so FastMCP builds the correct tool schema.
    if signature is not None:
        _wrapped.__signature__ = signature  # type: ignore[attr-defined]
    return _wrapped
