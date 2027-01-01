"""``repowise augment`` — hook-driven context enrichment for AI coding agents.

Reads Claude Code or Codex hook payloads from stdin (JSON) and writes
targeted enrichment back as a hook response.

Design philosophy: an enrichment hook is only valuable when it tells the
agent something the raw tool output didn't. Anything else is noise the
agent has to scroll past. So the hook fires on every Grep/Glob/Bash but
returns *nothing* most of the time, and only speaks up when there is
asymmetric, durable value:

  PostToolUse → Grep / Glob
    * Flood digest: a multi-file grep flood is served as a compact
      per-file digest via updatedToolOutput, with match counts and anchor
      line numbers per file, with the dropped tail named. Opt-in
      (hooks.search_digest), default off, Claude Code only. When it is
      not served, nothing is added: appending it beside the flood only
      grew the result.
    * Zero-result rescue: grep returned 0 hits but the wiki has a
      semantic match (FTS on docs, fuzzy symbol match, decision record
      mention). Surfaces the closest hit so the agent doesn't burn
      another round on a synonym.
    * Triage on flood: grep returned a large unfocused result set
      (>=_TRIAGE_THRESHOLD lines). Surfaces the top 3 files by
      PageRank so the agent can prioritise. The raw matches are still
      visible — this is just a ranking lens.
    * Skip otherwise: a focused result set means the agent already
      found what it wanted; further graph context is just noise.

Codex SessionStart: adds short repowise MCP usage guidance. (``UserPromptSubmit``
is still answered for installs predating its retirement, but nothing we ship
registers it any more — see :mod:`.codex`.)

  SessionStart (Claude Code)
    * Emits a context block only when it has something new: the index
      behind (with a changed-file count) or mid-update, plus the core-tool
      trust rule; a current index is silent. CLAUDE.md stays static and cache-friendly; live freshness
      arrives here instead. When active decisions are relevant to the
      session's working set, a capped standing-decisions block rides along.

  PostToolUse → Bash
    * After a successful git commit/merge/rebase/cherry-pick/pull, if
      the wiki HEAD has drifted from .repowise/state.json's last sync
      commit AND no `repowise update` is in flight AND we haven't
      already warned for this HEAD, emit a one-line stale-wiki notice.
    * After a full test run (pytest, go test, npm test, cargo test, ...),
      when aggregate coverage reports are newer than the index's last
      coverage ingest, start ``repowise coverage add`` on them in the
      background and say so in one line (opt-in: ``hooks.coverage_reingest: true``).
      Codex only here; Claude Code runs it from ``--coverage-only`` below.

  PostToolUse → Bash / PowerShell (Claude Code)
    * A long output of a command distill knows is served shortened via
      updatedToolOutput. The command itself ran untouched; see :mod:`.shell_output`.

  PostToolUse / PostToolUseFailure → Bash / PowerShell (``--coverage-only``)
    * The coverage re-ingest alone, from the repo-local Claude Code entries
      ``coverage_reingest.sync_repo_hook`` writes. A failing test run, which
      still writes its report, arrives as PostToolUseFailure.

  PostToolUse → Read
    * Skeleton replacement: an unbounded Read of a large indexed file is
      served as its skeleton via updatedToolOutput, elision markers and
      1-indexed line ranges intact, once per file per session. Opt-in
      (hooks.read_skeleton), default off.
    * Stale-read notice: when this file was Edited/Written after the
      session's previous Read of it, flag that earlier excerpts are stale.
      Once per file per session, never blocking.

  PostToolUse → Edit / Write
    * Record the edit in the per-session state file so a later Read can
      detect staleness. Claude clients additionally get a one-line notice
      when the edited file has a governing decision (once per session per
      decision, strictly capped); Codex lifecycle hooks instead get the
      index-staleness reminder below.

  PostToolUse → edit tools, Cursor afterFileEdit
    * Opt-in edit capture (``attribution.capture``): the lines the agent
      wrote, as hashes, in a local sidecar. Silent; see :mod:`.edit_capture`.

  PostToolUse → edit tools (Codex)
    * After file edits, emit a short reminder that the indexed context may
      be stale.

  PostToolUseFailure → Read / Edit / Write / Grep / Glob / NotebookEdit
    * Wrong-path rescue: the call failed because the path is not in this
      tree, and exactly one indexed file carries that basename. Names it.
      Silent on an ambiguous basename, a directory target, a path in another
      checkout, and on the failures where Claude Code already printed its
      own suggestion — the whole value here is that a rescue can be trusted.

There is intentionally NO PreToolUse handling. Earlier versions enriched
every Grep/Glob unconditionally with importers/dependencies/symbols; in
practice this added noise on the >70% of searches where the agent had
already located what it wanted. PostToolUse is strictly more informed —
it can see the actual result count — and is the only entry point now.

Operational invariants:
  * No LLM calls, no network. Pure local SQLite + Python.
  * Cold start budget: well under the 10s hook timeout. Heavy imports
    (sqlalchemy, asyncio) are deferred until we actually have work.
  * Graceful failure: any unexpected error exits 0 with empty stdout
    so a repowise problem never surfaces in the agent transcript.
"""

from __future__ import annotations

import contextlib
import json
import sys
from pathlib import Path
from typing import TextIO

import click

from repowise.cli._setup import configure_cli_logging
from repowise.cli.agent_adapters import adapter_for

from ._shared import HookResult, as_result, join_notices
from .bash_staleness import _handle_bash_post
from .codex import _handle_codex_context_event, _handle_post_edit_use
from .coverage_reingest import coverage_reingest_notice
from .decision_capture import commit_capture_notice
from .edit_capture import capture_edit
from .read_state import _handle_edit_post, _handle_read_post, _record_edit, bind_agent, bound_ids
from .release_notice import record_notice_shown, release_notice
from .search import _handle_search_post
from .served_reads import _handle_mcp_read_post, _log_read_after_served
from .session_start import _handle_claude_session_start, _handle_claude_subagent_start
from .shell_output import shorten_shell_output
from .wrong_path import _handle_tool_failure

#: One adapter per hook process, resolved from the ``--client`` marker. Every
#: "which tools does this agent call?" question below reads off it, so the
#: dispatcher carries no tool-name literals and a third harness needs no branch
#: here — see ``agent_adapters._REGISTRY``, which is the whole registration.
#:
#: This replaced a union of both harnesses' tool names, which routed a Codex
#: tool name for a Claude payload and vice versa. Harmless while the names
#: happened not to collide, and exactly the shape that stops being harmless
#: when a third agent names its editor something the second one already uses.
#:
#: Free at module scope: ``agent_adapters`` is stdlib-only by its own hot-path
#: contract, and ``tests/unit/cli/test_augment_hook_perf.py`` holds that.
_ADAPTERS: dict[str, object] = {}

#: Where :func:`_emit_response` writes; ``None`` is ``sys.stdout``. The hook
#: entry sets it and points ``sys.stdout`` at stderr, so a library that prints
#: (structlog does by default) cannot corrupt the JSON response.
_response_stream: TextIO | None = None


def _adapter(client: str | None):
    """The adapter for this invocation, memoized for the process."""
    key = client or ""
    adapter = _ADAPTERS.get(key)
    if adapter is None:
        adapter = _ADAPTERS[key] = adapter_for(client)
    return adapter


@click.command("augment")
@click.option(
    "--client",
    type=click.Choice(["codex", "cursor"]),
    default=None,
    help="Hook client marker. Codex and Cursor hooks pass this explicitly.",
)
@click.option(
    "--coverage-only",
    is_flag=True,
    default=False,
    help="Run only the coverage re-ingest for shell tools (the repo-local hook entry).",
)
@click.option(
    "--verbose",
    "-v",
    is_flag=True,
    default=False,
    help="Show debug logs from the hook pipeline.",
)
def augment_command(
    client: str | None = None, coverage_only: bool = False, verbose: bool = False
) -> None:
    """Enrich AI agent tool calls with codebase graph context (hook mode)."""
    configure_cli_logging(verbose=verbose)
    if client:
        from repowise.cli.platform import telemetry

        # The hook names its host; that beats reading the environment.
        telemetry.add_command_outcome(client=client)
    # stdout carries the hook response; logs go to stderr.
    with contextlib.suppress(ImportError):
        import structlog

        structlog.configure(logger_factory=structlog.PrintLoggerFactory(sys.stderr))
    try:
        _run_augment(client=client, coverage_only=coverage_only)
    except (SystemExit, KeyboardInterrupt):
        raise
    except Exception:
        # Hooks must never fail — exit silently on any error.
        sys.exit(0)


def _run_augment(*, client: str | None = None, coverage_only: bool = False) -> None:
    """Main entry point — reads stdin, dispatches to hook handlers."""
    raw = sys.stdin.read()
    if not raw.strip():
        return

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return

    # A subagent shares its parent's session id; its state must not.
    bind_agent(payload)
    event = payload.get("hook_event_name", "")
    tool_name = payload.get("tool_name", "")
    tool_input = payload.get("tool_input", {})
    cwd = payload.get("cwd", "")

    if coverage_only:
        _run_coverage_only(payload, client)
        return

    # Opt-in edit capture for AI attribution. First, so a slow enrichment
    # below cannot cost an event; it returns at once when capture is off.
    if event == "afterFileEdit" or (
        event == "PostToolUse" and tool_name in _adapter(client).edit_tool_names
    ):
        capture_edit(_adapter(client).name, payload)
    if event == "afterFileEdit":
        return

    if client == "codex" and event in ("SessionStart", "UserPromptSubmit"):
        session_id = payload.get("session_id", "")
        session_id = session_id if isinstance(session_id, str) else ""
        result = _handle_codex_context_event(event, cwd, session_id)
        if result:
            _emit_response(event, result, session_id)
        _count_run(cwd, session_id, event, "", emitted=bool(result))
        return

    if event == "SessionStart":
        # Claude Code lifecycle hook: live index-freshness + trust context,
        # plus the relevance-ranked standing-decisions block.
        session_id = payload.get("session_id", "")
        session_id = session_id if isinstance(session_id, str) else ""
        result = _handle_claude_session_start(cwd, session_id)
        # Shown to the person, not the agent: agents rarely pass the MCP
        # server's newer-release note on.
        notice = release_notice()
        wrote = bool(result or notice) and _emit_response(
            event, result or "", session_id, system_message=notice
        )
        if wrote and notice:
            # Only once it is written: a racing hook's copy is dropped.
            record_notice_shown()
        _count_run(cwd, session_id, event, "", emitted=bool(result or notice))
        return

    if event == "SubagentStart":
        session_id, agent_id = bound_ids()
        result = _handle_claude_subagent_start(cwd)
        if result:
            _emit_response(event, result, f"{session_id}/{agent_id}")
        _count_run(cwd, session_id, event, "", emitted=bool(result))
        return

    if event == "PostToolUseFailure":
        # A tool that just failed on a path this tree does not have is the one
        # moment the index can answer a question the agent actually asked.
        #
        # This event carries the failure in ``error`` and not in
        # ``tool_response``, which is PostToolUse-only, and it fires for a user
        # interrupt as well as for a real error. Both are load-bearing: reading
        # the wrong field is silence, and answering an interrupt is noise at
        # the moment the user asked for quiet.
        if payload.get("is_interrupt"):
            return
        session_id = payload.get("session_id", "")
        session_id = session_id if isinstance(session_id, str) else ""
        result = _handle_tool_failure(
            tool_name, tool_input, payload.get("error"), cwd, session_id=session_id
        )
        if result:
            _emit_response(event, result, session_id)
        _count_run(cwd, session_id, event, tool_name, emitted=bool(result))
        return

    if event != "PostToolUse":
        return

    tool_output = payload.get("tool_response", payload.get("tool_output", {}))
    session_id = payload.get("session_id", "")
    session_id = session_id if isinstance(session_id, str) else ""
    result = _handle_post_tool_use(
        tool_name,
        tool_input,
        tool_output,
        cwd,
        client=client,
        session_id=session_id,
    )
    wrote = bool(result) and _emit_response(event, result, session_id)
    if result.on_emitted is not None and _owns_bookkeeping(result, wrote, session_id):
        # Post-response bookkeeping, for the same reason _count_run is below:
        # the agent must not wait on accounting.
        with contextlib.suppress(Exception):
            result.on_emitted()
    _count_run(cwd, session_id, event, tool_name, emitted=bool(result))


def _run_coverage_only(payload: dict, client: str | None) -> None:
    """The coverage re-ingest for a shell call, success or failure, and nothing else."""
    event = payload.get("hook_event_name", "")
    tool_name = payload.get("tool_name", "")
    if event not in ("PostToolUse", "PostToolUseFailure") or payload.get("is_interrupt"):
        return
    if tool_name not in _adapter(client).shell_tool_names:
        return
    cwd = payload.get("cwd", "")
    session_id = payload.get("session_id", "")
    session_id = session_id if isinstance(session_id, str) else ""
    result = as_result(coverage_reingest_notice(payload.get("tool_input", {}), cwd, client))
    if result:
        _emit_response(event, result, session_id)
    _count_run(cwd, session_id, event, tool_name, emitted=bool(result))


def _count_run(cwd: str, session_id: str, event: str, tool: str, *, emitted: bool) -> None:
    """Bill this invocation to the hook-latency counter; never fails the hook.

    Deliberately after the response is written: the agent must not wait on
    bookkeeping, and a broken sidecar must not cost an enrichment that was
    already computed. The reported time therefore excludes this write itself.
    """
    if not session_id:
        return
    try:
        from repowise.cli.hook_ledger import _record_hook_run

        from ._shared import _find_repo_root

        repo_path = _find_repo_root(Path(cwd))
        if repo_path is not None:
            _record_hook_run(repo_path, session_id, event, tool, emitted=emitted)
    except Exception:
        return


def _owns_bookkeeping(result: HookResult, wrote: bool, session_id: str) -> bool:
    """Whether this process, not a twin of the same hook, writes the saving.

    The twin that claimed the emission writes its own row. One that also had a
    notice to add is another emission of the same replacement, so the
    replacement is claimed by itself too.
    """
    if not result:
        return True
    if not wrote or not isinstance(result.replacement, dict):
        return wrote
    mark = json.dumps(result.replacement, sort_keys=True)
    return _claim_emission("saving", f"{session_id}\x00{mark}")


def _emit_response(
    event: str, result: HookResult | str, session_id: str = "", *, system_message: str | None = None
) -> bool:
    """Write the hook JSON response to stdout.

    Two fields, and they are not alternatives: ``additionalContext`` is
    appended to what the agent sees, ``updatedToolOutput`` replaces the tool
    result outright. Claude Code accepts both together, and the Read surface
    can legitimately want both — a stale-read flag alongside a served
    skeleton.

    ``updatedToolOutput`` is typed by the tool being replaced, so it is
    whatever the handler built (an object for Read and Bash, a string for some
    other tools) and is written through unchanged. Claude Code validates it and
    falls back to the original output on a mismatch, so getting the shape
    wrong fails *quietly* from the agent's side — the row still says served.

    *system_message* is the top-level ``systemMessage``, which Claude Code
    shows to the person and not to the agent.

    Returns whether it wrote. Suppressed when an identical emission was just
    produced (see
    :func:`_claim_emission`) so two concurrently-registered repowise hooks —
    one bundled in the Claude Code plugin, one written to
    ``~/.claude/settings.json`` by ``repowise init`` — can't echo the same
    enrichment block twice on a single tool event.
    """
    result = as_result(result)
    replacement = result.replacement
    if replacement is None or isinstance(replacement, str):
        dedup_mark = replacement or ""
    else:
        dedup_mark = json.dumps(replacement, sort_keys=True)
    # Not keyed on *system_message*: of two hooks racing on one session start,
    # only one claims the day's release notice, and the other must still read
    # as the same emission.
    if not _claim_emission(event, f"{session_id}\x00{result.context or ''}\x00{dedup_mark}"):
        return False
    payload: dict[str, object] = {"hookEventName": event}
    if result.context:
        payload["additionalContext"] = result.context
    if replacement:
        payload["updatedToolOutput"] = replacement
    response: dict[str, object] = {"hookSpecificOutput": payload}
    if system_message:
        response["systemMessage"] = system_message
    out = _response_stream or sys.stdout
    out.write(json.dumps(response))
    out.flush()
    return True


# Window within which an identical (event, context) emission is treated as a
# duplicate. Generous enough to cover two hook processes racing on the same
# tool event, short enough that a genuinely repeated search later still speaks.
_EMIT_DEDUP_TTL_SECONDS = 8.0
# Markers live in a directory of their own. The system temp dir can hold
# hundreds of thousands of entries (151k on one Windows box), and listing it on
# a hook's hot path cost 0.2 s warm and several seconds cold, enough to trip
# Claude Code's hook timeout on the first emission of a session.
_MARKER_DIR_NAME = "repowise-augment"
_SWEEP_STAMP_NAME = ".sweep.stamp"
# Expired markers are inert (a stale one is taken over on the next claim), so
# they only cost disk entries; sweeping hourly keeps the directory small
# without listing it on every emission.
_SWEEP_INTERVAL_SECONDS = 3600.0
# Bounds one sweep's unlink cost. A sweep that hits the cap schedules the next
# one a short retry later instead of an hour later, so a backlog drains at up to
# 500 markers a minute while the hot path pays for at most one sweep a minute.
_MAX_MARKER_CLEANUP_PER_RUN = 500
_BACKLOG_RETRY_SECONDS = 60.0


def _marker_dir() -> Path | None:
    """This user's marker dir, or None when the path is not one we can trust.

    The temp dir can be shared between OS users (``/tmp``), so the name carries
    the uid where there is one and the dir is created 0o700. A path that is a
    symlink, not a directory, or owned by someone else is refused: the sweep
    unlinks what it lists, so it must only ever list a directory this user owns.
    """
    import os
    import stat
    import tempfile

    getuid = getattr(os, "getuid", None)  # absent on Windows, where temp is per-user
    name = _MARKER_DIR_NAME if getuid is None else f"{_MARKER_DIR_NAME}-{getuid()}"
    path = Path(tempfile.gettempdir()) / name
    with contextlib.suppress(FileExistsError):
        path.mkdir(mode=0o700)
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode):
        return None
    if getuid is not None and info.st_uid != getuid():
        return None
    return path


def _is_sweep_throttled(marker_dir: Path, now: float) -> bool:
    """Return True if a sweep ran within the last sweep interval; else claim this one."""
    stamp = marker_dir / _SWEEP_STAMP_NAME
    with contextlib.suppress(OSError):
        if now - stamp.stat().st_mtime < _SWEEP_INTERVAL_SECONDS:
            return True
    with contextlib.suppress(OSError):
        stamp.write_text(str(now), encoding="utf-8")
    return False


def _sweep_dir(marker_dir: Path, now: float, max_delete: int) -> bool:
    """Unlink expired markers; return True when the cap stopped the sweep early."""
    import os

    deleted = 0
    with contextlib.suppress(OSError), os.scandir(marker_dir) as entries:
        for entry in entries:
            if entry.name == _SWEEP_STAMP_NAME:
                continue
            with contextlib.suppress(OSError):
                if now - entry.stat().st_mtime > _EMIT_DEDUP_TTL_SECONDS:
                    os.unlink(entry.path)
                    deleted += 1
                    if deleted >= max_delete:
                        return True
    return False


def _cleanup_stale_markers(
    marker_dir: Path, now: float, max_delete: int = _MAX_MARKER_CLEANUP_PER_RUN
) -> None:
    """Delete expired markers from repowise's own marker dir, at most once per sweep interval."""
    import os

    if not _is_sweep_throttled(marker_dir, now) and _sweep_dir(marker_dir, now, max_delete):
        backdated = now - _SWEEP_INTERVAL_SECONDS + _BACKLOG_RETRY_SECONDS
        with contextlib.suppress(OSError):
            os.utime(marker_dir / _SWEEP_STAMP_NAME, (backdated, backdated))


def _take_over_stale_marker(marker: Path, now: float) -> bool:
    """Take over an existing marker if older than TTL. Return True if claimed."""
    with contextlib.suppress(OSError):
        if now - marker.stat().st_mtime <= _EMIT_DEDUP_TTL_SECONDS:
            return False
    with contextlib.suppress(OSError):
        marker.write_text(str(now), encoding="utf-8")
    return True


def _claim_emission(event: str, context: str) -> bool:
    """Return True if this caller may emit ``context`` for ``event`` now.

    Both repowise PostToolUse hooks fire on the same tool call and compute the
    same enrichment. A temp lock file keyed on the emission content lets
    exactly one win: the first caller creates it atomically and emits; a second
    caller within the TTL sees a fresh marker and stays silent. Fail-open — any
    error returns True so a dedup glitch can never swallow a real emission.

    The session id is part of the key (the caller folds it into *context*).
    Without it, two genuinely separate sessions that read the same file at the
    same point in their own tool sequence produce byte-identical notices, and
    the second one is silently swallowed. A subagent shares its parent's
    session id, so ``SubagentStart`` adds the ``agent_id`` to the key. The
    duplicates this exists to catch are two processes on *one* tool event,
    which by definition share a session.
    """
    import hashlib
    import os
    import time

    try:
        key = hashlib.sha1(f"{event}\x00{context}".encode(), usedforsecurity=False).hexdigest()[:16]
        marker_dir = _marker_dir()
        if marker_dir is None:
            return True
        marker = marker_dir / key
        now = time.time()
        claimed = False
        try:
            # O_EXCL: only the first concurrent caller creates the file.
            fd = os.open(str(marker), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            try:
                os.write(fd, str(now).encode())
            finally:
                os.close(fd)
            claimed = True
        except FileExistsError:
            # Someone emitted recently — defer unless the marker is stale, in
            # which case take it over (handles a real repeat search later, and
            # a crashed prior run that left the marker behind).
            claimed = _take_over_stale_marker(marker, now)
        if claimed:
            _cleanup_stale_markers(marker_dir, now)
        return claimed
    except Exception:
        return True


def _handle_post_tool_use(
    tool_name: str,
    tool_input: dict,
    tool_output: dict | str,
    cwd: str,
    *,
    client: str | None = None,
    session_id: str = "",
) -> HookResult:
    """Dispatch PostToolUse events from Claude or Codex.

    Read and Grep/Glob can replace the tool result, so they return a
    :class:`HookResult` themselves; every other branch yields plain additional
    context and keeps returning ``str | None``, which :func:`as_result` lifts
    here, so the two-field shape exists in one place rather than in eight.

    Every tool-name test below is the adapter's answer for *this* harness.
    """
    adapter = _adapter(client)
    if tool_name in adapter.edit_tool_names:
        return _edit_post(tool_input, cwd, client, session_id)
    if tool_name in adapter.read_tool_names:
        # Read-after-served KPI: logged to the ledger, never spoken about.
        _log_read_after_served(tool_input, tool_output, cwd, session_id)
        return _handle_read_post(tool_input, tool_output, cwd, session_id, adapter=adapter)
    if tool_name in adapter.shell_tool_names:
        return _shell_post(tool_name, tool_input, tool_output, cwd, client, session_id)
    if tool_name in adapter.search_tool_names:
        # The adapter reaches this one because the flood digest can *replace*
        # the tool output, and not every harness's protocol can honour that.
        return _handle_search_post(
            tool_name, tool_input, tool_output, cwd, session_id, adapter=adapter
        )
    if tool_name.startswith("mcp__") and "repowise" in tool_name.lower():
        # Served-content bookkeeping for the read-after-served KPI. Never
        # emits — measurement only.
        _handle_mcp_read_post(tool_output, cwd, session_id)
        return HookResult()
    return HookResult()


def _edit_post(tool_input: dict, cwd: str, client: str | None, session_id: str) -> HookResult:
    """The edit-tool surfaces.

    The edit-tool freshness notice is a Codex-only lifecycle hook, gated on
    the Codex client so the widened Claude matcher (Read|Edit|Write) can't
    emit Codex-flavored banners to Claude Code users. Both clients record
    the edit for the per-session stale-read state machine; Claude clients
    additionally get the once-per-decision governing-decision notice.
    """
    if client == "codex":
        _record_edit(tool_input, cwd, session_id)
        return as_result(_handle_post_edit_use(cwd, session_id=session_id, tool_input=tool_input))
    return as_result(_handle_edit_post(tool_input, cwd, session_id))


def _shell_post(
    tool_name: str,
    tool_input: dict,
    tool_output: dict | str,
    cwd: str,
    client: str | None,
    session_id: str,
) -> HookResult:
    """The shell surfaces.

    The PowerShell tool (Windows Claude Code) and Codex's several names for its
    shell all surface the same stdout/stderr response shape as Bash, so one
    handler covers them.
    """
    notice = join_notices(
        _handle_bash_post(tool_input, tool_output, cwd),
        commit_capture_notice(tool_input, tool_output, cwd, session_id),
        # Claude Code gets this from its own ``--coverage-only`` entry.
        coverage_reingest_notice(tool_input, cwd, client) if client == "codex" else None,
    )
    shortened = shorten_shell_output(
        tool_name, tool_input, tool_output, cwd, session_id, _adapter(client)
    )
    return shortened._replace(context=notice)
