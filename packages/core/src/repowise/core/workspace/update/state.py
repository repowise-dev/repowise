"""HEAD, commit and ``state.json`` helpers shared by the workspace update paths."""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from contextlib import closing, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ...analysis.git_cli import run_git
from ..config import WorkspaceConfig

# Re-exported from the pipeline-free ``repowise.core.workspace.state`` so
# every existing ``from repowise.core.workspace.update import ...`` import
# keeps working.
from ..state import (  # noqa: F401
    _ANCESTRY_CACHE_MAX,
    IndexedCommit,
    _ancestry_cache,
    _older_commit,
    read_repo_state,
    read_state_commit,
    resolve_indexed_commit,
)

_log = logging.getLogger("repowise.workspace.update")


def owe_rescore(repo_path: Path) -> None:
    """Make every update re-score *repo_path* until one has done it.

    Written before a graph is rebuilt: the graph's own stamp moves with the
    rebuild, so a run that stops before the scores would leave no trace of it.
    """
    from ...fsutils import atomic_write_text

    state = read_repo_state(repo_path)
    state["health_analyzer_version"] = 0
    atomic_write_text(repo_path / ".repowise" / "state.json", json.dumps(state, indent=2))


def get_head_commit(repo_path: Path) -> str | None:
    """Return the current HEAD commit SHA via git, or ``None``."""
    try:
        result = run_git(["rev-parse", "HEAD"], repo_path, timeout=10)
        if result.returncode == 0:
            return result.stdout.strip()
    except Exception:
        pass
    return None


def commit_ts(repo_path: Path, sha: str) -> float | None:
    """Committer time of *sha*, or None when git cannot say."""
    try:
        # ``log.showSignature`` would print the signature check before the time.
        args = ["log", "-1", "--no-show-signature", "--format=%ct", sha]
        return float(run_git(args, repo_path, timeout=10).stdout)
    except Exception:
        return None


def count_commits_between(repo_path: Path, base: str, head: str) -> int:
    """Return the number of commits between *base* and *head*, or 0 on error."""
    try:
        result = run_git(["rev-list", "--count", f"{base}..{head}"], repo_path, timeout=10)
        if result.returncode == 0:
            return int(result.stdout.strip())
    except Exception:
        pass
    return 0


def commit_exists(repo_path: Path, sha: str) -> bool:
    """Return True when *sha* resolves to a commit in *repo_path*.

    The incremental path must verify this itself: ``ChangeDetector`` returns
    an **empty** diff for unresolvable refs, which would masquerade as "no
    changes" and let the caller bump ``last_sync_commit`` past commits that
    were never indexed (e.g. after a rebase or an aggressive ``git gc``).
    """
    try:
        result = run_git(["cat-file", "-e", f"{sha}^{{commit}}"], repo_path, timeout=10)
        return result.returncode == 0
    except Exception:
        return False


def clear_stale_update_pending(repo_path: Path, indexed_head: str | None) -> None:
    """Drop ``.repowise/.update.pending`` once the index has caught up to it.

    A deferred update records the latest HEAD in this marker; the update that
    holds the lock calls this on success. The marker is kept only when it
    points strictly *ahead* of ``indexed_head``, or at the checked-out commit
    (after an amend or a rebase the indexed one is no ancestor); equal, older
    and unresolvable commits are cleared.
    """
    pending_path = repo_path / ".repowise" / ".update.pending"
    try:
        pending_head = pending_path.read_text(encoding="utf-8").strip()
    except OSError:
        return
    if pending_head and indexed_head and pending_head != indexed_head:
        try:
            # indexed_head is an ancestor of pending_head => strictly ahead,
            # keep it.
            ahead = run_git(
                ["merge-base", "--is-ancestor", indexed_head, pending_head], repo_path, timeout=10
            )
            if ahead.returncode == 0 or pending_head == get_head_commit(repo_path):
                return
        except Exception:
            pass
    with suppress(OSError):
        # A commit turned away while git answered has replaced it: that one is waiting.
        if pending_path.read_text(encoding="utf-8").strip() == pending_head:
            pending_path.unlink(missing_ok=True)


def read_index_synced_at(repo_path: Path) -> str | None:
    """ISO time *repo_path*'s index last synced (``crud.index_synced_at``), or None.

    Plain ``sqlite3``, read-only, so sync callers and ones already on an event
    loop can ask. ``None`` for a non-SQLite store or an unreadable one.
    """
    import sqlite3

    from sqlalchemy.engine import make_url

    from ...persistence.database import get_configured_db_url, get_repo_db_path

    # Not ``resolve_db_url``: its default creates ``.repowise/``, which would
    # make an unindexed member look indexed.
    configured = get_configured_db_url()
    if configured is None:
        db_file = get_repo_db_path(repo_path)
    else:
        url = make_url(configured)
        if not url.drivername.startswith("sqlite"):
            return None
        db_file = Path(url.database or "")
    if not db_file.is_file():
        return None
    try:
        with closing(sqlite3.connect(f"{db_file.as_uri()}?mode=ro", uri=True)) as conn:
            if configured is None:
                # A repo-local store holds one repository row.
                row = conn.execute("SELECT updated_at FROM repositories LIMIT 1").fetchone()
            else:
                row = conn.execute(
                    "SELECT updated_at FROM repositories WHERE local_path = ?",
                    (str(repo_path),),
                ).fetchone()
    except (sqlite3.Error, ValueError):
        return None
    return synced_at_iso(row[0] if row else None)


def synced_at_iso(raw: str | None) -> str | None:
    """A raw ``repositories.updated_at`` cell as the ISO sync time, or None."""
    from ...utc import as_utc

    try:
        synced_at = as_utc(datetime.fromisoformat(raw)) if raw else None
    except ValueError:
        return None
    return synced_at.isoformat() if synced_at else None


def stamp_workspace_entry(entry: Any, repo_path: Path, head: str | None) -> None:
    """Record a member's finished sync on its workspace entry.

    The time is the store's own sync stamp so the config and every DB reader
    agree; now only when the store cannot be read.
    """
    entry.indexed_at = read_index_synced_at(repo_path) or datetime.now(UTC).isoformat()
    entry.last_commit_at_index = head


def sync_workspace_state_from_disk(
    workspace_root: Path,
    ws_config: WorkspaceConfig,
    *,
    save_if_changed: bool = True,
) -> list[str]:
    """Refresh ``WorkspaceConfig`` entries from each repo's on-disk
    ``state.json``.

    A child repo can be updated outside the workspace orchestrator (the
    user runs ``repowise update`` inside the child dir directly), which
    drifts ``RepoEntry.last_commit_at_index`` (and ``indexed_at``, from the
    repo's own store) away from the actual values. Call this before any
    workspace-level decision that reads from ``ws_config`` so we never act on
    stale info.

    Returns the list of aliases that changed.
    """
    changed = [
        entry.alias
        for entry in ws_config.repos
        if _refresh_entry_from_disk(entry, (workspace_root / entry.path).resolve())
    ]
    if changed and save_if_changed:
        try:
            ws_config.save(workspace_root)
        except Exception:
            # Saving is best-effort — the in-memory sync still happened.
            _log.warning("Could not persist synced workspace config", exc_info=True)
    return changed


def _refresh_entry_from_disk(entry: Any, abs_path: Path) -> bool:
    """Copy the member's on-disk commit and sync time onto *entry*; True if either moved."""
    if not abs_path.is_dir():
        return False
    moved = False
    for attr, disk in (
        ("last_commit_at_index", read_state_commit(abs_path)),
        ("indexed_at", read_index_synced_at(abs_path)),
    ):
        if disk is not None and disk != getattr(entry, attr):
            setattr(entry, attr, disk)
            moved = True
    return moved


def check_repo_staleness(
    repo_path: Path,
    last_commit: str | None,
) -> tuple[bool, str | None, int]:
    """Check if a repo has new commits since *last_commit*, or owes work without one.

    With HEAD unmoved, an index is still stale when a version stamp moved
    (:func:`stamps_moved`), other code built its graph or a page is stale, as
    the single-repo update treats them.

    Returns ``(is_stale, current_head, commits_behind)``.
    """
    current_head = get_head_commit(repo_path)
    if current_head is None:
        return False, None, 0

    if last_commit is None:
        # Never indexed — treat as stale
        return True, current_head, 0

    if current_head == last_commit:
        return stamps_moved(repo_path) or _store_owes_work(repo_path), current_head, 0

    behind = count_commits_between(repo_path, last_commit, current_head)
    return True, current_head, behind


def _store_owes_work(repo_path: Path) -> bool:
    """Whether a page is stale or the stored graph is outdated, which only an update clears.

    One open of the store for both: this runs for each member on every update.
    """
    from ...persistence.crud.pages import get_stale_structural_file_paths
    from ...persistence.crud.repository import read_repo_store
    from ...pipeline.persist import stored_graph_outdated

    state = read_repo_state(repo_path)

    async def _owes(session: Any, repo: Any) -> bool:
        return bool(
            await get_stale_structural_file_paths(session, repo.id)
        ) or await stored_graph_outdated(session, repo, state)

    try:
        return bool(read_repo_store(repo_path, _owes))
    except Exception:
        _log.warning("Could not ask the index of %s what it owes", repo_path, exc_info=True)
        return False


def stamps_moved(repo_path: Path) -> bool:
    """Whether an indexed repo's health, security, git history or extractor stamp is behind.

    Work no commit explains: rows scored by an older health analyzer, findings
    an older security scanner wrote, git rows written under older history
    rules, or documents read by another set of document extractors. A repo
    with no recorded sync, or no local store and no configured database, has
    no rows for either stamp to describe. Under a configured database the repository row is not looked
    up: this check stays offline, and a member with a moved stamp but no rows
    there is reported stale on purpose, since the full index that update falls
    back to writes the rows it is missing.
    """
    from ...analysis.health import health_analyzer_changed
    from ...analysis.security.patterns import security_scanner_changed
    from ...ingestion.extractor_claims import extractor_claims_moved
    from ...ingestion.git_indexer import git_history_stale
    from ...ingestion.language_set import language_set_moved
    from ...persistence.database import has_db_store

    state = read_repo_state(repo_path)
    if not state.get("last_sync_commit") or not has_db_store(repo_path):
        return False
    return (
        health_analyzer_changed(state)
        or security_scanner_changed(state)
        or git_history_stale(state)
        or extractor_claims_moved(state)
        or language_set_moved(state)
    )


def restamp_changed_sync_commit(repo_path: Path, previous: str | None, current: str | None) -> None:
    """Move the repository row to a ``last_sync_commit`` a state write just changed.

    The CLI and server state writers call this (the workspace updater awaits
    :func:`reconcile_repo_head_commit` itself), so a path that advances the
    sync commit leaves the row on the same commit, whatever HEAD its persist
    step read (a pull during a long run moves it). An unchanged commit is left
    alone: the "up to date" paths stamp it themselves. The state file is
    already written, so a failure here is logged, not raised.
    """
    if not current or current == previous:
        return

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        # Ceiling: callers must be off-loop; skipped here, the resolver still
        # reads the ancestor pair this leaves correctly.
        _log.warning("Skipped the repository row restamp for %s: called on an event loop", repo_path)
        return
    try:
        asyncio.run(reconcile_repo_head_commit(repo_path, current))
    except Exception:
        _log.warning("Could not restamp the repository row for %s", repo_path, exc_info=True)


async def reconcile_repo_head_commit(repo_path: Path, head: str | None) -> None:
    """Advance the DB freshness for *repo_path* after a sync-check to *head*.

    The "up to date" skip and the no-relevant-changes incremental path bump
    ``last_sync_commit`` without re-running the persistence that stamps the
    ``repositories`` row, which the server reads for the indexed commit and
    the "indexed at" time. Stamps ``head_commit`` only on drift, and advances
    ``updated_at`` on drift or once per UTC day, so a repeat check the same
    day leaves the store untouched. The index age and the editor-file stamp
    read it in days; a surface showing the full time shows the first check
    of the day. Creates a missing row in an existing store (a
    configured database counts as existing); a no-op when no store exists.
    The single head-commit stamper for the CLI and workspace update paths.
    """
    from ...persistence.database import has_db_store, resolve_db_url

    if not head or not has_db_store(repo_path):
        return

    from ...persistence import (
        create_engine,
        create_session_factory,
        get_session,
        init_db,
        upsert_repository,
    )
    from ...persistence.crud import get_repository_by_path, index_synced_at

    url = resolve_db_url(repo_path)
    engine = create_engine(url)
    try:
        await init_db(engine)
        sf = create_session_factory(engine)
        async with get_session(sf) as session:
            repo = await get_repository_by_path(session, str(repo_path))
            if repo is None:
                await upsert_repository(
                    session,
                    name=repo_path.name,
                    local_path=str(repo_path),
                    head_commit=head,
                )
            else:
                now = datetime.now(UTC)
                synced = index_synced_at(repo)
                if repo.head_commit != head or synced is None or synced.date() < now.date():
                    repo.head_commit = head
                    repo.updated_at = now
                    await session.flush()
    finally:
        await engine.dispose()


def member_error(exc: Exception) -> str:
    """Why a workspace member failed, and for a damaged index what to do about it."""
    from ...damaged_index import way_out
    from ...persistence.database import get_configured_db_url
    from ..store import _corrupt

    cause = getattr(exc, "orig", None) or exc
    damaged = isinstance(cause, sqlite3.DatabaseError) and _corrupt(cause)
    if damaged and get_configured_db_url() is None:
        return f"its index cannot be read ({cause}). {way_out(where=' in that repo')}"
    return str(exc)


async def stored_index_counts(repo_path: Path) -> tuple[int, int] | None:
    """``(files, symbols)`` as persisted for *repo_path*, or ``None`` when unreadable.

    The ``count_files`` / ``count_symbols`` figures ``workspace list`` and
    ``status`` show, so an update reports what it stored rather than what it
    parsed this run: a run with nothing to re-parse parsed nothing.
    """
    # Never raises: a count the store cannot give must not fail the update.
    try:
        from ...persistence import create_engine, create_session_factory, get_session
        from ...persistence.crud import count_files, count_symbols, get_repository_by_path
        from ...persistence.database import has_db_store, resolve_db_url

        if not has_db_store(repo_path):
            return None
        engine = create_engine(resolve_db_url(repo_path))
        try:
            async with get_session(create_session_factory(engine)) as session:
                repo = await get_repository_by_path(session, str(repo_path))
                if repo is None:
                    return None
                return (
                    await count_files(session, repo.id),
                    await count_symbols(session, repo.id),
                )
        finally:
            await engine.dispose()
    except Exception:
        _log.debug("Could not read stored index counts for %s", repo_path, exc_info=True)
        return None
