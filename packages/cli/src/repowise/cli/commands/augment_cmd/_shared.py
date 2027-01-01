"""Leaf helpers shared across the augment submodules.

These import nothing from sibling submodules so the package import graph
stays acyclic: ``search``/``read_state``/``bash_staleness``/``codex`` all
depend on ``_shared``, never the other way around.
"""

from __future__ import annotations

import tempfile
import time
from collections.abc import Callable, Iterable
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

from repowise.cli import hook_ledger as _hook_ledger


class HookResult(NamedTuple):
    """What one PostToolUse handler wants the hook to do.

    ``context`` is appended to what the agent sees (``additionalContext``);
    ``replacement`` *replaces* the tool result outright
    (``updatedToolOutput``). Most handlers only ever set ``context``, so
    :func:`as_result` lifts their bare ``str | None`` into this shape and the
    two-field response is assembled in exactly one place.

    ``replacement`` is ``str | dict`` because Claude Code validates it against
    the *replaced tool's own* output schema, not a common one: ``Bash`` takes
    ``{"stdout", "stderr", ...}``, ``Read`` takes ``{"type", "file": {...}}``. Handing Read a string
    is rejected with ``does not match Read's output shape`` and the original
    output is used — see :func:`read_skeleton.as_read_output`.

    ``on_emitted`` is bookkeeping the handler wants done *after* the response
    reaches the agent — savings accounting, counters. Anything here is off the
    critical path by construction, which is the only way to keep it honest:
    a docstring promising "this runs after the response" is not enforcement,
    and the first version of this got it wrong.
    """

    context: str | None = None
    replacement: str | dict | None = None
    on_emitted: Callable[[], None] | None = None

    def __bool__(self) -> bool:
        return bool(self.context or self.replacement)


def as_result(value: HookResult | str | None) -> HookResult:
    """Normalize a handler return into a :class:`HookResult`."""
    if isinstance(value, HookResult):
        return value
    return HookResult(context=value or None)


def join_notices(*notices: str | None) -> str | None:
    """One context block from several handlers, or ``None`` when all are quiet."""
    spoken = [n for n in notices if n]
    return "\n".join(spoken) if spoken else None


#: Wall clock at the first moment repowise code runs in this hook process.
#: Every ledger row carries the elapsed time to its own write, which is the
#: part of hook latency repowise controls. It is a *lower bound* on what the
#: user waits: the interpreter start and the click import happen before this
#: module loads, and the response is written after. Claude Code records the
#: true end-to-end figure as ``attachment.durationMs``, which the transcript
#: pass in :mod:`repowise.core.sessions.efficacy` writes over the top.
#: Re-exported, not defined: the clock and the build stamp are the rewrite
#: hook's too, so both live in :mod:`repowise.cli.hook_ledger` and there is one
#: of each. Bound at *this* module's scope on purpose — ``_shared`` is imported
#: as augment starts, so ``hook_ledger._T0`` is captured then rather than at
#: the first ledger write, which would stamp every firing with ~0 ms.
#: ``hook_ledger`` is free to import: its module scope is ``os`` and ``time``.
_elapsed_ms = _hook_ledger._elapsed_ms
emitting_build = _hook_ledger.emitting_build

#: Total time one hook process may spend waiting on a locked index (wiki.db).
#: A busy timeout applies per statement, so a locked index used to cost one
#: wait per query, 30s each on the ORM path, and ran past the agent's 10s
#: hook timeout. A read in WAL mode never waits, so this only bounds the
#: contended case. The savings ledger writes keep their own timeouts: they
#: contend with sibling hook processes, and a lost write is lost data.
_SQLITE_WAIT_BUDGET_MS = 1500
#: The budget counts from process start, so a slow start can spend it before
#: any wait. The floor keeps a short grace for a writer's brief commit.
_SQLITE_WAIT_FLOOR_S = 0.25


def sqlite_wait_s(cap_s: float) -> float:
    """Busy timeout for the next index connection: *cap_s*, or what is left
    of this process's :data:`_SQLITE_WAIT_BUDGET_MS`, never under the floor."""
    left_s = (_SQLITE_WAIT_BUDGET_MS - _elapsed_ms()) / 1000
    return min(cap_s, max(_SQLITE_WAIT_FLOOR_S, left_s))


def _ledger_key(surface: str, category: str, text: str) -> str:
    """Efficacy-ledger id for one emission, keyed on the text itself.

    The text is the one part of a firing that survives verbatim into the
    transcript, so keying on it lets the update-time classifier
    (:func:`repowise.core.sessions.efficacy.ledger_key`, which must stay
    identical to this) find the very row the hook wrote and settle whether the
    agent acted on it. Keying on the inputs instead would not work: the flood
    digest's input is the whole grep output, which the transcript does not
    keep. Doubling as the once-per-session dedup key is free — the same
    enrichment worded the same way has nothing new to say.
    """
    import hashlib

    digest = hashlib.sha1(text.encode("utf-8", "replace"), usedforsecurity=False).hexdigest()[:12]
    return f"{surface}:{category}:{digest}"


def _extract_output_text(tool_output: object) -> str:
    """Pull the textual portion of a Claude Code tool_output, defensively.

    Claude Code's hook payload shape varies by tool: Bash/PowerShell
    surface ``stdout``/``stderr``, Grep surfaces a structured dict
    (``mode``/``content``/``filenames``), Glob a bare ``filenames`` list.
    We only need a string we can count newlines in, so we accept any of
    the shapes captured from real hook payloads.
    """
    if isinstance(tool_output, str):
        return tool_output
    if not isinstance(tool_output, dict):
        return ""
    for key in ("output", "result", "content", "stdout", "text"):
        val = tool_output.get(key)
        if isinstance(val, str) and val:
            return val
        if isinstance(val, list):
            # Some shapes wrap content as [{"type": "text", "text": "..."}].
            parts = []
            for item in val:
                if isinstance(item, str):
                    parts.append(item)
                elif isinstance(item, dict):
                    t = item.get("text") or item.get("content")
                    if isinstance(t, str):
                        parts.append(t)
            if parts:
                return "\n".join(parts)
    # Grep files_with_matches / Glob: a list of paths, one per line.
    filenames = tool_output.get("filenames")
    if isinstance(filenames, list):
        parts = [f for f in filenames if isinstance(f, str)]
        if parts:
            return "\n".join(parts)
    return ""


#: Hard ceiling on an ``updatedToolOutput`` string. Undocumented but observed;
#: a replacement that does not fit is skipped rather than cut, because the
#: elision markers that make an omission recoverable live at the end.
MAX_OUTPUT_CHARS = 10_000


def hook_flag_enabled(repo_path: Path, flag: str, *, default: bool = False) -> bool:
    """True when ``hooks.<flag>`` is on for this repo. Fails closed.

    *default* answers when the config or the key is absent; a surface that is
    on by default passes ``True`` and is switched off by ``<flag>: false``. A
    config that cannot be read or parsed still reads as off.

    Every hook surface that *replaces* a tool result is opt-in behind one of
    these, and they are all written by the single init consent (see
    :func:`repowise.cli.helpers.save_hook_surface_enabled`). The env override
    is ``REPOWISE_HOOK_<FLAG>``, upper-cased, for a one-session A/B.

    Deliberately not :func:`repowise.core.repo_config.load_repo_config`: that
    import is not free and this runs before the gates that would justify it.
    Same open-plus-lazy-yaml shape as ``rewrite_hook._load_commands_config``,
    with the opposite default: that one fails open because distilling is on by
    default, these fail closed because replacing a tool result is not.
    """
    import os

    override = os.environ.get(f"REPOWISE_HOOK_{flag.upper()}")
    if override is not None:
        return override.strip().lower() in ("1", "true", "yes", "on")
    path = repo_path / ".repowise" / "config.yaml"
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return default
    except (OSError, ValueError):
        # ValueError covers UnicodeDecodeError: a config with a latin-1 byte in
        # it means "cannot tell", which for an opt-in means no.
        return False
    # Substring pre-check before the yaml import: a repo that has a config but
    # not this key is the common case, and it should not pay ~70ms to learn so.
    # The parse below is still what decides; this only rules out.
    if flag not in text:
        return default
    try:
        import yaml

        from repowise.core.settings.model import parse_flag

        data = yaml.safe_load(text) or {}
        hooks = data.get("hooks")
        value = hooks.get(flag) if isinstance(hooks, dict) else None
        if value is None:
            return default
        # A value that is neither on nor off reads as off: these fail closed.
        return parse_flag(value)
    except Exception:
        return False


def listed_tools(repo_path: Path, client: str | None, names: Iterable[str]) -> frozenset[str]:
    """Which of *names* the MCP server here lists to this hook's *client*.

    *client* is the ``--client`` marker (``None`` is Claude Code). The rule is
    the server's own, over the repo's ``mcp.tools``, so hook text names a tool
    only when the agent was listed it. A config that cannot be read reads as
    unset. Called only on paths that already emit text, never per tool call.
    """
    from repowise.core.registry.tool_selection import listed_default_tools

    override = None
    try:
        from repowise.core.repo_config import load_repo_config

        mcp = load_repo_config(repo_path).get("mcp")
        tools = mcp.get("tools") if isinstance(mcp, dict) else None
        override = tools if isinstance(tools, (str, list)) else None
    except Exception:
        pass
    return listed_default_tools(names, client=client or "claude_code", override=override)


#: The counterfactual's own table. Deliberately *not* the ``savings`` ledger:
#: every row there is an event that happened, and ``repowise saved`` sums them
#: into a headline figure that is already published. A forgone saving did not
#: happen, and adding it to that sum would inflate a real number with a
#: hypothetical one, the precise misreading the caveat exists to prevent.
_FORGONE_TABLE_SQL = (
    "CREATE TABLE IF NOT EXISTS forgone_savings ("
    "created_at REAL NOT NULL, source TEXT NOT NULL, path TEXT NOT NULL, "
    "raw_tokens INTEGER NOT NULL, distilled_tokens INTEGER NOT NULL, "
    "filter TEXT NOT NULL DEFAULT '')"
)

#: ``filter`` arrived after the table did. Two replacing surfaces now share the
#: ``hook-read`` source — the skeleton and the re-read collapse — so ``source``
#: alone can no longer say which one forwent what, and summing by source would
#: report each surface's counterfactual as both of them. Rows written before
#: this column carry ``''`` and are attributed to neither.
_FORGONE_MIGRATION_SQL = "ALTER TABLE forgone_savings ADD COLUMN filter TEXT NOT NULL DEFAULT ''"


def _omission_db(repo_path: Path, *, create: bool = False) -> Path | None:
    """The omission store, or None when this repo has not opted into one.

    Path spelled out rather than imported: the constants live in
    ``distill.store``, which imports structlog: 250ms to learn that a repo
    without an omission store has no omission store. Kept in sync by
    ``test_the_omission_store_path_matches_distills``. With *create*, a repo
    with ``.repowise/`` but no store yet gets one, once, without that import.
    """
    db_path = repo_path / ".repowise" / "omissions" / "omissions.db"
    if db_path.exists():
        return db_path
    if not create:
        return None
    try:
        from repowise.core.savings.recorder import ensure_sidecar

        return ensure_sidecar(repo_path)
    except Exception:
        return None


def record_saving(
    repo_path: Path,
    *,
    source: str,
    filter_name: str,
    command: str,
    raw_tokens: int,
    distilled_tokens: int,
    hook_adapter: str | None = None,
    session_id: str | None = None,
    avoided_file: str | None = None,
    omission_ref: str | None = None,
) -> None:
    """Bill one replacement to the savings ledger so ``repowise saved`` sees it.

    *avoided_file* is the repo-relative path whose Read this replacement stood
    in for, credited once per *session_id* as a file not opened. *omission_ref*
    is the stored original a shortened output's marker names.

    Writes the legacy row and the canonical event. The legacy one stays until
    the costs endpoint, the overview headline and ``repowise saved`` read the
    canonical report instead; writing both means this change neither regresses
    a published figure nor claims the old row improved.

    Writes only in a repo that opted in with ``.repowise/``. Any failure is
    swallowed, because accounting must not cost the agent an enrichment that
    is already computed.
    """
    db_path = _omission_db(repo_path, create=True)
    if db_path is None:
        return
    try:
        import sqlite3

        from repowise.core.distill.tracking import record_saving as _record
        from repowise.core.savings.schema import initialize_savings_schema

        con = sqlite3.connect(str(db_path), timeout=2, isolation_level=None)
        try:
            # One version read when current. Repairs a store another process
            # created but had not finished initializing when this one opened it.
            # A store a newer Repowise owns is left alone.
            if not initialize_savings_schema(con):
                return
            _record(
                con,
                filter_name=filter_name,
                source=source,
                command=command,
                raw_tokens=raw_tokens,
                distilled_tokens=distilled_tokens,
            )
            _record_event(
                con,
                repo_path,
                filter_name=filter_name,
                raw_tokens=raw_tokens,
                distilled_tokens=distilled_tokens,
                hook_adapter=hook_adapter,
                session_id=session_id,
                avoided_file=avoided_file,
                omission_ref=omission_ref,
            )
        finally:
            con.close()
    except Exception:
        return


def _record_event(
    connection: object,
    repo_path: Path,
    *,
    filter_name: str,
    raw_tokens: int,
    distilled_tokens: int,
    hook_adapter: str | None,
    session_id: str | None = None,
    avoided_file: str | None = None,
    omission_ref: str | None = None,
) -> None:
    """Record the canonical event for one hook replacement. Never raises.

    Written on the connection this function's caller already opened, which is
    the point. Reaching the ledger through ``OmissionStore`` would import
    ``distill.store`` and therefore structlog -- roughly 250ms, on the surface
    whose entire justification is latency, and the exact import
    :func:`_omission_db` spells its path out to avoid. This still runs before
    the hook process exits, so the agent does wait on it; "after the response
    is computed" is not the same as free.

    Attribution is real here rather than ``unknown``. The hook was handed the
    serving agent's own adapter, so which agent saved these tokens is evidence,
    not a guess. The session and subagent ids come from the same hook payload
    (:func:`.read_state.bind_agent`); a subagent's payload adds an ``agent_id``
    to its parent's ``session_id``. Ids the event contract would refuse are
    left out rather than costing the event.

    Pricing is read from cache only, never resolved. Detecting the agent's
    model means scanning local transcripts -- around six seconds when the
    repository has no Codex history -- and this is a fresh process per tool
    call, so it could not amortize that even once. An unpriced event is the
    correct outcome here; the report counts priced and unpriced tokens
    separately, and the next distill or MCP call refills the cache for us.
    """
    try:
        from datetime import UTC, datetime

        from repowise.core.agents.identity import slug_for_hook_adapter
        from repowise.core.savings import recorder
        from repowise.core.savings.correlation import new_event_id, scoped_idempotency_key
        from repowise.core.savings.pricing import resolve_pricing_snapshot

        from .read_state import bound_ids

        agent = slug_for_hook_adapter(hook_adapter)
        # Not ``session_id``: that parameter is the host session the files credit keys on.
        ledger_session_id, subagent_id = (_ledger_id(value) for value in bound_ids())
        event_id = new_event_id()
        pricing = resolve_pricing_snapshot(repo_path, allow_scan=False, agent=agent)
        recorder.record_event_on(
            connection,
            repo_path,
            {
                "event_id": event_id,
                "idempotency_key": scoped_idempotency_key(str(repo_path), "hook", event_id),
                "occurred_at": datetime.now(UTC),
                "surface": "hook",
                "integration": agent,
                "agent": agent,
                "session_id": ledger_session_id,
                "subagent_id": subagent_id,
                "operation": filter_name,
                "evidence_kind": "measured",
                "estimator": "chars_per_token_floor_v1",
                "token_unit": "estimated_tokens",
                "result_state": "success",
                "is_usable": True,
                "baseline_input_tokens": raw_tokens,
                "pre_budget_input_tokens": raw_tokens,
                "delivered_input_tokens": distilled_tokens,
                "host_session_id": session_id or None,
                "omission_refs": (omission_ref,) if omission_ref else (),
                "avoided_files": ((avoided_file, raw_tokens),) if avoided_file else (),
                **(pricing.as_payload() if pricing else {}),
            },
        )
    except Exception:
        return


def record_file_read(repo_path: Path, session_id: str, rel: str) -> None:
    """Note an agent Read of a path this session was credited as not opening.

    Deferred like :func:`record_saving` and gated by the caller to paths the
    session state says were credited, so an ordinary Read writes nothing.
    Never creates the sidecar and never raises. Skips the schema check: a
    credit to cancel exists only in a ledger already carrying the files tables.
    """
    db_path = _omission_db(repo_path)
    if db_path is None or not session_id:
        return
    try:
        import sqlite3

        from repowise.core.savings.recorder import record_file_read_on

        con = sqlite3.connect(str(db_path), timeout=2, isolation_level=None)
        try:
            record_file_read_on(con, repo_path, session_id, rel)
        finally:
            con.close()
    except Exception:
        return


#: The event contract's bound on an id. A longer one would reject the event.
_MAX_LEDGER_ID = 128


def _ledger_id(value: str) -> str | None:
    """*value* as a ledger id, or None when empty or longer than the contract allows."""
    return value if 0 < len(value) <= _MAX_LEDGER_ID else None


def record_forgone(
    repo_path: Path,
    *,
    source: str,
    path: str,
    raw_tokens: int,
    distilled_tokens: int,
    filter_name: str = "",
) -> None:
    """Record a saving this repo *would* have made, had the surface been on.

    Never creates the omission store: a saving that did not happen is no
    reason to open a ledger. Writes into the
    separate ``forgone_savings`` table so a hypothetical can never be summed
    into the published figure.
    """
    db_path = _omission_db(repo_path)
    if db_path is None:
        return
    try:
        import sqlite3

        from repowise.core.savings.schema import is_newer_store

        con = sqlite3.connect(str(db_path), timeout=2)
        try:
            if is_newer_store(con):
                return
            con.execute(_FORGONE_TABLE_SQL)
            if "filter" not in {r[1] for r in con.execute("PRAGMA table_info(forgone_savings)")}:
                con.execute(_FORGONE_MIGRATION_SQL)
            con.execute(
                "INSERT INTO forgone_savings "
                "(created_at, source, path, raw_tokens, distilled_tokens, filter) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (time.time(), source, path, raw_tokens, distilled_tokens, filter_name),
            )
            con.commit()
        finally:
            con.close()
    except Exception:
        return
    _record_opportunity(
        repo_path,
        filter_name=filter_name or source,
        raw_tokens=raw_tokens,
        distilled_tokens=distilled_tokens,
    )


def _record_opportunity(
    repo_path: Path,
    *,
    filter_name: str,
    raw_tokens: int,
    distilled_tokens: int,
) -> None:
    """Record a forgone saving as an observed opportunity. Never raises.

    An opportunity, not an event, and that distinction is the whole reason this
    is a separate function: this repository did not save these tokens, it only
    could have. The canonical ledger keeps the two in different tables so no
    later aggregation can accidentally sum a hypothetical into what was actually
    achieved.

    The path is deliberately not carried over. The legacy table stores it to
    tell a user which file to turn the surface on for; an opportunity row only
    needs the size of what was missed, and a repo-relative path is still a path.
    """
    try:
        from datetime import UTC, datetime

        from repowise.core.savings import recorder
        from repowise.core.savings.correlation import new_event_id

        recorder.record_opportunity(
            repo_path,
            {
                "observation_id": new_event_id(),
                "occurred_at": datetime.now(UTC),
                "integration": "unknown",
                "kind": f"hook_surface_disabled:{filter_name}",
                "estimated_potential_input_tokens": max(raw_tokens - distilled_tokens, 0),
            },
        )
    except Exception:
        return


@lru_cache(maxsize=8)
def _find_roots(cwd: Path) -> tuple[Path, Path] | None:
    """``(checkout, store)`` for *cwd*: where its files are, where its index is.

    Walks up to the first directory with ``.repowise/``, which is both. A
    linked git worktree with no ``.repowise/`` of its own, met on the way up,
    reads its main checkout's index instead: the checkout is the worktree, the
    store is the main checkout (see
    :func:`repowise.cli._helpers.paths.borrowed_index_base`).

    ``~/.repowise`` is the user-level config dir and a ``.repowise`` at the
    system temp ROOT is always a stray artifact (a tool that indexed with
    cwd=$TMP), so neither counts as a repo opt-in; repos legitimately created
    UNDER either directory still match.

    Memoized: one hook invocation asks several times with the same cwd, and
    the walk costs up to 20 ``resolve()``/``is_dir()`` syscall pairs. The
    cache lives only as long as the hook process, so it cannot go stale.
    """
    from repowise.cli._helpers.paths import borrowed_index_base
    from repowise.core.repo_config import has_repo_index

    current = Path(cwd).resolve()
    try:
        skip = {Path.home().resolve(), Path(tempfile.gettempdir()).resolve()}
    except (OSError, RuntimeError):
        skip = set()
    for _ in range(20):
        if current not in skip:
            if has_repo_index(current):
                return current, current
            base = borrowed_index_base(current)
            if base is not None:
                return current, base
        parent = current.parent
        if parent == current:
            break
        current = parent
    return None


def _find_repo_root(cwd: Path) -> Path | None:
    """The directory whose ``.repowise/`` answers for *cwd*, or ``None``.

    Every read and ledger write goes here. In a linked worktree that borrows
    its main checkout's index this is the main checkout, so file paths must be
    made relative to :func:`_checkout_root` instead.
    """
    roots = _find_roots(cwd)
    return roots[1] if roots is not None else None


def _checkout_root(cwd: Path, repo_path: Path) -> Path:
    """Where *cwd*'s files live when *repo_path*'s index answers for it.

    The worktree when it borrows *repo_path*'s index, else *repo_path*.
    Repo-relative paths, file reads and git commands use this; the index,
    config and ledger use *repo_path*.
    """
    roots = _find_roots(cwd)
    return roots[0] if roots is not None and roots[1] == repo_path else repo_path


def _borrowed_index(cwd: Path, repo_path: Path) -> bool:
    """True when *cwd* is a worktree reading *repo_path*'s index.

    That index describes the main checkout's indexed commit, not this
    branch, so surfaces anchored on exact lines or on the index's own
    freshness stay quiet here.
    """
    return _checkout_root(cwd, repo_path) != repo_path
