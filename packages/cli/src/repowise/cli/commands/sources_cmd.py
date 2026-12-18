"""``repowise sources sync``: fetch from every configured plugin source into the index.

The same sync runs in ``repowise update`` for configured sources
(:func:`sync_after_update`; issue sources at its start, the rest at its end), where a failing source costs one line and never
the update. ``repowise init`` runs the issue sources before its history walk
(:func:`sync_before_index`). See :mod:`repowise.core.source_sync`.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import click
from rich.markup import escape

from repowise.cli.helpers import console, run_async
from repowise.cli.output import emit_json, emit_refusal, format_option, notice_console

_log = logging.getLogger("repowise.sources")

_COLORS = {
    "stored": "green",
    "not_due": "dim",
    "busy": "dim",
    "unavailable": "yellow",
    "not_configured": "yellow",
}
#: Ended with nothing wrong: stored, nothing due yet, or another sync of it running.
_FINE = frozenset({"stored", "not_due", "busy"})

#: The reason a ``--source`` run that did not store exits with, by its state.
#: A state a source reports outside these is ``source_not_stored``.
_SOURCE_REASONS = {
    "not_configured": "source_not_configured",
    "refused": "source_refused",
    "unavailable": "source_unavailable",
    "failed": "source_failed",
}


@click.group(name="sources")
def sources_group() -> None:
    """Fetch from the sources plugins register (a database, a profiler, an issue tracker)."""


async def _sync(
    repo_path: Path, planned: list[Any], *, named: bool = False
) -> list[dict[str, Any]] | None:
    """Run each configured source in *planned* into the index; ``None`` with no index.

    Each source runs under its lock (:func:`~repowise.core.source_sync.source_lock`;
    another sync of it still running after a short wait skips it as ``busy``)
    and in its own session, committed before its cursor is kept, and a source
    that raises past ``run_fetch`` costs only its own row. With *named*
    (``--source``), a source whose settings are set runs even where it does not
    apply, so its own refusal says why.
    """
    from repowise.cli.helpers import get_db_url_for_repo, reconcile_schema_best_effort
    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.crud import get_repository_by_path
    from repowise.core.source_sync import busy, not_configured, source_lock

    url = get_db_url_for_repo(repo_path)
    await reconcile_schema_best_effort(url)
    engine = create_engine(url)
    try:
        factory = create_session_factory(engine)
        async with get_session(factory) as session:
            if await get_repository_by_path(session, str(repo_path)) is None:
                return None
        results = []
        for p in planned:
            if not (p.configured or (named and p.settings_ready)):
                results.append(not_configured(p))
                continue
            try:
                with source_lock(repo_path, p) as held:
                    # Skipped, it writes nothing: the sync holding the lock keeps the cursor.
                    results.append(await _sync_one(repo_path, p, factory) if held else busy(p))
            except (OSError, ValueError) as exc:  # its lock or ledger: this source only
                _log.warning("source %s not synced: %s", p.ledger_id, type(exc).__name__)
                results.append(_failed(p, exc))
        return results
    finally:
        await engine.dispose()


async def _sync_one(repo_path: Path, p: Any, factory: Any) -> dict[str, Any]:
    """Sync *p* from the cursor its ledger keeps and keep the new one; the caller holds its lock."""
    from repowise.core.persistence import get_session
    from repowise.core.persistence.crud import get_repository_by_path
    from repowise.core.source_sync import ledger_cursor, ledger_entry, record_result, sync_source

    # Strict: a ledger that cannot be read fails the source before it fetches.
    cursor = ledger_cursor(ledger_entry(repo_path, p, strict=True), p)
    try:
        async with get_session(factory) as session:
            repo = await get_repository_by_path(session, str(repo_path))
            result, fetched = await sync_source(
                p,
                session=session,
                repo=repo,
                repo_path=repo_path,
                cursor=cursor,
            )
        # Only now, with the batches committed, may the cursor move past them.
        cursor = fetched
    except Exception as exc:  # one source must not cost the others
        _log.warning("source %s failed: %s", p.ledger_id, type(exc).__name__)
        result = _failed(p, exc)
    record_result(repo_path, p, result, cursor)
    return result


def _failed(p: Any, exc: BaseException) -> dict[str, Any]:
    """A source whose sync raised: only the exception's type, never its text."""
    return {
        "source": p.name,
        "seam": p.seam.name,
        "state": "failed",
        "batches": 0,
        "counts": {},
        "message": type(exc).__name__,
        "next_command": "repowise plugins",
        "missing": [],
    }


def _plural(n: int, noun: str) -> str:
    return f"{n} {noun}{'' if n == 1 else 's'}"


def _stored_text(r: dict[str, Any]) -> str:
    """What a sync stored: issue links (and how many name a bug), runs, else batches."""
    counts = r.get("counts") or {}
    if "links" in counts:
        text = f"stored {_plural(counts['links'], 'issue link')}"
        bugs = counts.get("bug_links", 0)
        return f"{text} ({bugs} to a bug or incident)" if bugs else text
    if "runs" in counts:
        return f"stored {_plural(counts['runs'], 'run')}"
    return f"stored {r['batches']} batch{'es' if r['batches'] != 1 else ''}"


def _what(r: dict[str, Any]) -> str:
    """How the sync of one source ended, in words."""
    if r["state"] == "stored":
        what = _stored_text(r)
        # The source's note about the runs it stored.
        return f"{what}. {r['message']}" if r["message"] else what
    if r["state"] in ("not_due", "busy") and r["message"]:
        return r["message"]  # a quiet line of its own: when it is due, or who is syncing it
    what = r["state"].replace("_", " ")
    return f"{what}: {r['message']}" if r["message"] else what


def _line(r: dict[str, Any], *, in_update: bool = False) -> str:
    """One source's result, ending with the command to run next.

    Inside ``repowise update`` a ``repowise update`` next command is dropped:
    the update running is that command.
    """
    color = _COLORS.get(r["state"], "red")
    # A message is a sentence of its own; the line adds its one period.
    what = _what(r).rstrip(". ")
    seams = r.get("seams")
    name = f"[bold]{escape(r['source'])}[/bold]"
    label = f"{name} ({escape(' and '.join(seams))})" if seams else f"{r['seam']} {name}"
    head = f"{label}: [{color}]{escape(what)}[/{color}]"
    command = r.get("next_command")
    if not command or (in_update and command == "repowise update"):
        return f"{head}."
    return f"{head}. Next: [cyan]{escape(command)}[/cyan]"


def _merged(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*results* with the seams of one source that ended the same way on one line.

    A plugin on two seams (Sentry's errors and issues) missing one token says so once.
    """
    out: list[dict[str, Any]] = []
    seen: dict[tuple[Any, ...], dict[str, Any]] = {}
    for r in results:
        if r["state"] == "stored":
            out.append(r)  # each seam's tally is its own
            continue
        key = (r["source"], r["state"], r.get("message"), r.get("next_command"))
        if key in seen:
            first = seen[key]
            first["seams"] = [*first.get("seams", [first["seam"]]), r["seam"]]
            continue
        seen[key] = dict(r)
        out.append(seen[key])
    return out


def _planned(repo_path: Path, only: str | None, fmt: str) -> list[Any]:
    """The sources to report, narrowed to *only*; refuses an unreadable config or unknown name."""
    from repowise.cli.ui import repo_environ
    from repowise.core.repo_config import RepoConfigError, load_repo_config
    from repowise.core.source_sync import plan_sources

    try:
        planned = plan_sources(load_repo_config(repo_path), repo_environ(repo_path), root=repo_path)
    except RepoConfigError as exc:
        emit_refusal(
            "config_unreadable", str(exc), fmt, remedy="Fix the file, then run this again."
        )
        raise AssertionError("unreachable") from None
    if only is None:
        return planned
    planned = [p for p in planned if p.name == only]
    if not planned:
        _refuse_unknown_source(repo_path, only, fmt)
    return planned


#: What a refusal of a catalog id says, by the catalog row's state.
_CATALOG_REFUSALS = {
    "not_installed": "No source named {id} is registered. Install the {title} plugin: {next}",
    "not_loaded": "No source named {id} is registered. {package} is installed but did not load: "
    "`repowise plugins` says why.",
}


def _refuse_unknown_source(repo_path: Path, only: str, fmt: str) -> None:
    """Refuse *only*; a catalog id's refusal names the command that adds it."""
    from repowise.cli.ui import repo_environ
    from repowise.core.plugins.catalog import catalog_rows, entry

    item = entry(only)
    rows = catalog_rows(repo_path, signals={}, environ=repo_environ(repo_path)) if item else []
    row = next((r for r in rows if r.entry is item), None)
    if row is None or row.next_command in (None, f"repowise sources sync --source {only}"):
        emit_refusal(
            "unknown_source",
            f"No source named {only} is registered.",
            fmt,
            remedy="`repowise plugins` lists each source under its seam.",
            next_command="repowise plugins",
        )
        return
    template = _CATALOG_REFUSALS.get(row.state, "{title} has no source to sync here. Next: {next}")
    emit_refusal(
        "unknown_source",
        template.format(id=only, title=item.title, package=item.package, next=row.next_command),
        fmt,
        remedy=item.unlocks,
        next_command=row.next_command,
        plugin=item.id,
    )


def _say_none_installed(repo_path: Path, fmt: str) -> None:
    if fmt == "json":
        emit_json({"repo": str(repo_path), "sources": [], "next_command": "repowise plugins"})
        return
    notice_console(fmt).print(
        "No plugin source is installed. Install a plugin that registers one "
        "(an evidence-source). Next: [cyan]repowise plugins[/cyan]"
    )


@sources_group.command("sync")
@click.option("--source", "only", default=None, help="Sync only the source with this name.")
@click.option("--path", default=None, help="Repo path (defaults to cwd).")
@format_option()
def sources_sync_command(only: str | None, path: str | None, fmt: str) -> None:
    """Fetch from every configured source and store what it returns.

    A source is configured once every setting it needs has a value. Each one
    prints what it stored, or why it did not and the command to run next.
    Exits non-zero only when the source named by --source is unknown or did
    not store.
    """
    from repowise.cli.helpers import resolve_command_target

    repo_path = resolve_command_target(path=path).single_repo_path()
    planned = _planned(repo_path, only, fmt)
    if not planned:
        _say_none_installed(repo_path, fmt)
        return
    results = run_async(_sync(repo_path, planned, named=only is not None))
    if results is None:
        emit_refusal(
            "no_index",
            "This repository has no index to store into.",
            fmt,
            remedy="Run `repowise init`, then sync again.",
            next_command="repowise init",
        )
        return
    from repowise.cli.commands.next_cmd import next_pointer, pointer_line
    from repowise.cli.platform.telemetry import record_source_synced

    for r in results:
        record_source_synced(r["source"], r["state"])
    if fmt != "json":
        for r in _merged(results):
            console.print(_line(r))
    _refresh_agent_files(repo_path, results, notice_console(fmt))
    # The next rung, once this sync's lines and any agent-file refresh are out.
    pointer = next_pointer(repo_path)
    if fmt == "json":
        emit_json({"repo": str(repo_path), "sources": results, "next": pointer})
    elif line := pointer_line(pointer):
        console.print(line)
    failed = next((r for r in results if r["state"] not in _FINE), None)
    if only is not None and failed is not None:
        from repowise.cli.errors import failed_exit

        raise failed_exit(_SOURCE_REASONS.get(failed["state"], "source_not_stored"))


def _configured_at(repo_path: Path, *, before: bool) -> list[Any]:
    """The configured sources that sync before (*before*) or after an index; [] for a broken config.

    A broken config is the update's or the init's own to report. Raises what
    loading a plugin raises, which the caller turns into one line.
    """
    from repowise.cli.ui import repo_environ
    from repowise.core.repo_config import RepoConfigError, load_repo_config
    from repowise.core.source_sync import plan_sources

    try:
        config = load_repo_config(repo_path)
    except RepoConfigError:
        return []
    # This repo's own .env, never another workspace member's. One that cannot
    # be read raises, so the caller says the sources did not sync.
    environ = repo_environ(repo_path)
    return [
        p
        for p in plan_sources(config, environ, root=repo_path)
        if p.configured and p.seam.before_update == before
    ]


def _say_not_synced(exc: Exception) -> None:
    _log.warning("source sync skipped: %s", type(exc).__name__)
    console.print(
        f"[yellow]Sources not synced ({escape(type(exc).__name__)}).[/yellow] "
        "Next: [cyan]repowise sources sync[/cyan]"
    )


def _say_synced(results: list[dict[str, Any]]) -> None:
    for r in results:
        console.print(f"Sources: {_line(r, in_update=True)}")


def sync_after_update(repo_path: Path, *, before: bool = False) -> None:
    """Run every configured source after ``repowise update``; never raises.

    With *before*, run instead the sources whose seam syncs at the start of
    the update (``issue-source``), so the update reads what they stored.
    With no configured source this reads nothing past the plugin list and
    writes nothing. A source that fails prints one line and the update
    carries on.
    """
    try:
        planned = _configured_at(repo_path, before=before)
        if not planned:
            return
        results = run_async(_sync(repo_path, planned)) or []
    except Exception as exc:  # a source must never fail the update
        _say_not_synced(exc)
        return
    _say_synced(results)
    _refresh_agent_files(repo_path, results, console)


def _refresh_agent_files(repo_path: Path, results: list[dict[str, Any]], notices: Any) -> None:
    """Re-render the agent files when an evidence source stored a run, as
    ``evidence add`` does, so their production errors and speed-work lines
    appear with the first synced run instead of at the update after it. Never
    raises: the runs are stored, and a stale agent file costs only that line."""
    try:
        from repowise.cli.commands.evidence_cmd import _refresh_agent_files as refresh

        # ``runs`` is the evidence seam's tally (an issue sync counts links), read
        # from the result so the source seam stays the runner's import alone.
        if any(r["state"] == "stored" and (r.get("counts") or {}).get("runs") for r in results):
            refresh(repo_path, notices)
    except Exception:
        _log.debug("sources sync: agent file refresh skipped", exc_info=True)


def sync_before_index(repo_path: Path) -> None:
    """Run the sources an update runs first (``issue-source``) before ``repowise init`` indexes; never raises.

    What they store is in the index before the history walk reads it, so the
    first index counts a commit linked to a bug issue as a fix, as an update
    after ``repowise sources sync`` would. Same sources, ledger and lines as
    that sync. The repository row is created first, since there may be no
    index yet. With no configured source this reads nothing past the plugin
    list and touches neither the network nor the index.
    """
    try:
        planned = _configured_at(repo_path, before=True)
        if not planned:
            return
        results = run_async(_sync_into_new_index(repo_path, planned)) or []
    except Exception as exc:  # a source must never fail the init
        _say_not_synced(exc)
        return
    _say_synced(results)


async def _sync_into_new_index(repo_path: Path, planned: list[Any]) -> list[dict[str, Any]] | None:
    from repowise.cli._repo_session import open_repo_db

    engine, _, _ = await open_repo_db(repo_path)
    await engine.dispose()
    return await _sync(repo_path, planned)
