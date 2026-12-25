"""One logical MCP invocation, as seen by every layer that measures part of it.

No single middleware layer can account for a tool call on its own, and that is
why the numbers were wrong rather than merely incomplete. The three input sizes
the accounting contract wants are observable at three different depths:

* the **raw tool output**, visible only inside the innermost budget layer,
  before anything has been shed;
* the **counterfactual baseline**, computable only at the savings layer, because
  the estimators read fields (``results[].target_path``,
  ``targets[].skeleton.full_tokens``) that a later budget pass may drop;
* the **delivered payload**, final only after the outermost budget has run,
  which is *after* the old ledger row was written.

So the invocation gets an identity at the outermost layer and each depth records
what only it can see. One event per call, measured where each number is true.

The carrier is a context variable rather than a parameter because FastMCP builds
each tool's input schema from its signature: threading state through the call
would change the schema every layer is carefully written to preserve.
"""

from __future__ import annotations

import contextlib
import functools
import logging
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any
from weakref import WeakKeyDictionary

from repowise.core.agents.identity import UNKNOWN_AGENT
from repowise.core.savings.correlation import new_event_id

logger = logging.getLogger(__name__)


@dataclass
class Interaction:
    """What one MCP tool call accumulated on its way out."""

    event_id: str
    tool: str
    #: Set by the budget layers, which already resolve it; recording it here
    #: saves a third resolution per call on a path that runs per tool use.
    repo_root: str | None = None
    agent: str = UNKNOWN_AGENT
    identity_metadata: dict[str, str] = field(default_factory=dict)
    session_id: str | None = None
    request_id: str | None = None
    #: The counterfactual the answer replaced, when one could be derived.
    baseline_input_tokens: int | None = None
    #: Raw tool output before any budget shed anything, sized in the shape it
    #: is delivered in (trust envelope and lean pass applied to a copy).
    pre_budget_input_tokens: int | None = None
    #: Why an in-band ``{"error": ...}`` reply failed, as a fixed slug for
    #: telemetry. Set where the error payload is built; see :data:`ERROR_REASONS`.
    error_reason: str | None = None
    #: Where that error was built: ``tool`` (the tool's own error reply) or
    #: ``exception`` (the failure shield shaped an exception).
    error_source: str | None = None
    #: The kind of LLM provider the call synthesised with (see
    #: :func:`repowise.core.providers.llm.specs.provider_kind`).
    provider_kind: str | None = None
    #: Wall time in whole ms per named stage, from :data:`STAGES`.
    stage_ms: dict[str, int] = field(default_factory=dict)
    #: What set get_answer's confidence, from :data:`GRADE_REASONS`, when this
    #: call graded the answer (not on a cache hit or an answer built before
    #: synthesis).
    grade_reason: str | None = None
    #: Why get_answer's model call gave no answer, from :data:`SYNTHESIS_FAILURES`.
    synthesis_failure: str | None = None
    #: get_why's call shape and the repository's decisions in force, as the
    #: fixed labels of :data:`WHY_MODES` and :data:`WHY_IN_FORCE_BUCKETS`.
    why_mode: str | None = None
    why_in_force: str | None = None
    #: Files this call served in place of a Read, with one Read's tokens each,
    #: noted where the counterfactual already sized them. Capped like the
    #: ledger's per-event list (``MAX_AVOIDED_FILES``); first size per path wins.
    avoided_files: dict[str, int] = field(default_factory=dict)

    def observe_pre_budget(self, tokens: int | None) -> None:
        """Record the raw size, first positive writer only.

        Both budget layers run this closure, and the innermost one runs first,
        so the first value is the only one that has seen the untrimmed output.

        Non-positive values are refused rather than accepted, because the
        failure modes of the two later reporters are ``0`` and ``None``, not an
        exception. Letting a ``0`` win would pin the raw size at zero and report
        a call that shed megabytes as having saved nothing -- silently, and only
        on the responses big enough to fail serialization.
        """
        if self.pre_budget_input_tokens is None and tokens is not None and tokens > 0:
            self.pre_budget_input_tokens = tokens

    def note_avoided_file(self, path: str, tokens: int) -> None:
        """Note *path* as served in place of a Read costing *tokens*."""
        from repowise.core.savings.contracts import MAX_AVOIDED_FILES

        if path in self.avoided_files or len(self.avoided_files) >= MAX_AVOIDED_FILES:
            return
        self.avoided_files[path] = tokens


_CURRENT: ContextVar[Interaction | None] = ContextVar("_repowise_mcp_interaction", default=None)

#: Per-connection attribution, resolved once and reused.
#:
#: ``clientInfo`` is announced at initialize and cannot change within a session,
#: so resolving it per event would be pure repetition on a hot path. Keyed
#: weakly on the session object, so a closed connection's entry goes away with
#: it rather than accumulating for the life of the server.
_SESSIONS: WeakKeyDictionary[Any, tuple[str, dict[str, str], str]] = WeakKeyDictionary()

#: Keys each connection has already seen once: the file reads it was credited
#: with (sha256 digests), and the once-a-session notes a tool adds. Weak for the
#: same reason as :data:`_SESSIONS`: the record ends with the connection.
_CREDITED_READS: WeakKeyDictionary[Any, set[bytes]] = WeakKeyDictionary()


def current() -> Interaction | None:
    """The invocation in flight, or ``None`` outside one."""
    return _CURRENT.get()


def first_credit(read: bytes) -> bool:
    """Whether this connection is being credited with *read* for the first time."""
    return first_in_session(read)


def first_in_session(key: bytes, *, without_session: bool = True, remember: bool = True) -> bool:
    """Whether this connection sees *key* for the first time, remembering it unless told not to.

    A call with no session to remember it by answers *without_session*.
    """
    session = _session()
    if session is None:
        return without_session
    try:
        seen = _CREDITED_READS.setdefault(session, set())
    except TypeError:  # a session that cannot be weak-referenced
        return without_session
    if key in seen:
        return False
    if remember:
        seen.add(key)
    return True


#: Every ``error_reason`` a tool call can report. Fixed slugs, never message text.
#: ``git_unavailable``: git is missing or cannot read the repository.
#: ``no_repository``: the served path is not inside a git repository.
#: ``timeout``: a bounded git read ran out of time. ``no_provider``: the tool
#: needs an LLM provider and none is configured.
ERROR_REASONS = frozenset(
    {
        "not_found",
        "invalid_args",
        "no_index",
        "index_behind",
        "server_stale",
        "internal",
        "git_unavailable",
        "no_repository",
        "timeout",
        "no_provider",
    }
)


#: Where an error reply was built. ``tool``: the tool's own error payload.
#: ``exception``: the failure shield shaped an exception the tool raised.
ERROR_SOURCES = frozenset({"tool", "exception"})

#: Every stage a call can time. ``retrieve`` and ``synthesize`` are get_answer's;
#: the rest are get_change_risk's blocks.
STAGES = frozenset(
    {
        "retrieve",
        "synthesize",
        "score",
        "health_delta",
        "impacted_tests",
        "patch_coverage",
        "prior_fixes",
        "measured",
        "cross_repo",
        "in_repo_contracts",
        "branch_overlap",
    }
)


def note_error_reason(reason: str, *, source: str = "tool") -> None:
    """Record why the call in flight is answering with an error. Never raises.

    The first note wins: the site that built the payload knows best, and an
    outer layer that sees the same failure must not overwrite it.
    """
    live = _CURRENT.get()
    if live is not None and live.error_reason is None and reason in ERROR_REASONS:
        live.error_reason = reason
        if source in ERROR_SOURCES:
            live.error_source = source


def note_provider_kind(provider: Any) -> None:
    """Record the kind of provider the call in flight synthesises with. Never raises."""
    live = _CURRENT.get()
    if live is None:
        return
    with contextlib.suppress(Exception):
        from repowise.core.providers.llm.specs import provider_kind

        live.provider_kind = provider_kind(getattr(provider, "provider_name", None))


#: What set a get_answer grade. A synthesized answer starts ``dominant`` (high),
#: ``under_floor`` (dominant under the score high needs: medium) or
#: ``not_dominant`` (medium), or keeps the high an ``earned`` route gave it;
#: otherwise the last gate that demoted it names it. A reply without synthesis
#: names why it graded as it did.
GRADE_REASONS = frozenset(
    {
        "dominant",
        "earned",
        "not_dominant",
        "under_floor",
        "off_topic",
        "hedge",
        "hedge_unserved",
        "absent_name",
        "cut_off",
        "admitted_gap",
        "identifier",
        "split_name",
        "clause",
        "value",
        "citation",
        "named_file",
        "claim",
        "exclusivity",
        "withheld",
        "lookup",
        "coverage",
        "agreement_floor",
        "non_dominant_ceiling",
        "caller_names",
        "synthesis_failed",
        "graph_answered",
        "lead_off_top",
        "weak_retrieval",
        "named_body",
        "retrieval",
    }
)


#: Why a synthesis call gave no answer: our deadline cancelled it, the provider
#: refused the key, rate limited it, raised anything else, or returned no text.
SYNTHESIS_FAILURES = frozenset({"timeout", "key_rejected", "rate_limited", "error", "empty"})


def note_synthesis_failure(kind: str) -> None:
    """Record why the call in flight's synthesis gave no answer. Never raises."""
    live = _CURRENT.get()
    if live is not None and kind in SYNTHESIS_FAILURES:
        live.synthesis_failure = kind


#: get_why's call shapes: the dashboard, a path, a question, every repository.
WHY_MODES = frozenset({"health", "path", "query", "workspace"})
#: Decisions in force in the served repository, as a range.
WHY_IN_FORCE_BUCKETS = frozenset({"0", "1-9", "10+"})


def note_why_call(mode: str, in_force: int | None = None) -> None:
    """Record get_why's call shape and the decisions in force, bucketed. Never raises."""
    live = _CURRENT.get()
    if live is None or mode not in WHY_MODES:
        return
    live.why_mode = mode
    if isinstance(in_force, int) and in_force >= 0:
        live.why_in_force = "0" if in_force == 0 else "1-9" if in_force < 10 else "10+"


def note_grade_reason(reason: str | None) -> None:
    """Record what set the call in flight's get_answer grade. Never raises."""
    live = _CURRENT.get()
    if live is not None and reason in GRADE_REASONS:
        live.grade_reason = reason


def note_stage_ms(stage: str, ms: float) -> None:
    """Record *stage*'s wall time on the call in flight. Never raises.

    A stage that runs twice in one call keeps the sum.
    """
    live = _CURRENT.get()
    if live is not None and stage in STAGES:
        live.stage_ms[stage] = live.stage_ms.get(stage, 0) + round(ms)


def timed_stage(stage: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Decorate an async function so its wall time is noted as *stage*."""

    def decorate(fn: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(fn)
        async def wrapped(*args: Any, **kwargs: Any) -> Any:
            started = time.perf_counter()
            try:
                return await fn(*args, **kwargs)
            finally:
                note_stage_ms(stage, (time.perf_counter() - started) * 1000)

        return wrapped

    return decorate


def error_reply(reason: str, reply: dict[str, Any]) -> dict[str, Any]:
    """Return *reply*, a tool's top-level ``{"error": ...}`` answer, with *reason* noted.

    Every top-level error dict is built inside this call, so none leaves
    without a reason; a test holds that, and every *reason* passed here to
    :data:`ERROR_REASONS`. Error cards nested inside an ok reply (one target of
    several) do not use it: they must not claim the call's reason.
    """
    note_error_reason(reason)
    if reason == "invalid_args":
        from repowise.server.mcp_server._argument_shapes import unrecognized

        # A key the tool does not have was dropped before the tool ran; name
        # it beside the tool's own, so the retry needs no schema lookup.
        reply.update(unrecognized())
    return reply


@contextmanager
def begin(tool: str) -> Iterator[Interaction]:
    """Open an invocation, mint its id, and attribute it. Never raises."""
    interaction = Interaction(event_id=new_event_id(), tool=tool)
    try:
        interaction.agent, interaction.identity_metadata, interaction.session_id = _attribution()
        interaction.request_id = _request_id()
    except Exception:  # pragma: no cover - attribution is best-effort
        logger.debug("mcp attribution failed for %s", tool, exc_info=True)
    token = _CURRENT.set(interaction)
    try:
        yield interaction
    finally:
        _CURRENT.reset(token)


def _context() -> Any | None:
    """The FastMCP request context, or ``None`` when there is no live request.

    ``get_context()`` swallows the missing-contextvar ``LookupError`` and hands
    back a context whose ``session`` property then raises, so both have to be
    guarded here rather than at the call site.

    With the server module never imported there is no request to be inside,
    and importing it costs a CLI command that opens an invocation (see
    ``repowise.cli.tool_bridge``) about two seconds for that answer.
    """
    server = sys.modules.get("repowise.server.mcp_server._server")
    if server is None:
        return None
    try:
        return server.mcp.get_context()
    except Exception:
        return None


def _session() -> Any | None:
    """The live connection's session, or ``None`` outside a request.

    ``session`` is a property that raises ``ValueError`` outside a request
    rather than returning None, and ``getattr`` with a default does not
    suppress an exception raised by a property, so the access is the guard.
    """
    context = _context()
    if context is None:
        return None
    try:
        return context.session
    except ValueError:
        return None


def _attribution() -> tuple[str, dict[str, str], str | None]:
    """Resolve who is calling, once per connection.

    Returns ``unknown`` for a client that announced nothing. Never the CLI's
    auto-detection fallback: guessing here would file one host's traffic under
    another, which is worse than admitting we cannot tell.
    """
    from repowise.core.savings.normalization import normalize_mcp_identity

    session = _session()
    if session is None:
        return UNKNOWN_AGENT, {}, None

    cached = _SESSIONS.get(session)
    if cached is not None:
        return cached

    announced = None
    params = getattr(session, "client_params", None)
    client_info = getattr(params, "clientInfo", None)
    if client_info is not None:
        announced = getattr(client_info, "name", None)
    agent, metadata = normalize_mcp_identity(announced)

    # A server-minted namespace, not a protocol value: stdio exposes no session
    # id, and the JSON-RPC request id is client-chosen and per-request. This is
    # stable for the life of the connection, which is what a session means here.
    resolved = (agent, metadata, new_event_id())
    with contextlib.suppress(TypeError):  # a session that cannot be weak-referenced
        _SESSIONS[session] = resolved
    return resolved


def _request_id() -> str | None:
    """The JSON-RPC request id, for correlation only.

    Client-chosen and connection-scoped, so it is never an event id and is
    hashed rather than stored by the time it reaches the ledger.
    """
    context = _context()
    if context is None:
        return None
    try:
        value = context.request_id
    except Exception:
        return None
    return str(value) if value not in (None, "") else None
