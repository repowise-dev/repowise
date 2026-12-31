"""Checks 1-4b: git, ``.repowise/``, hooks, settings, database, state.json, freshness, store format."""

from __future__ import annotations

import os
from pathlib import Path as _DoctorPath

from repowise.cli.helpers import db_configured, read_state, run_async
from repowise.core.damaged_index import damaged_index
from repowise.core.fsutils import directory_bytes

from .._types import DoctorCheck, _check
from .context import CheckContext, open_store, sqlite_page_counts
from .settings import settings_rows


async def _page_count(session: object, repo_id: str) -> int:
    """Count this repository's pages in SQL.

    Counted in the database rather than by measuring a fetched list. The
    previous spelling took ``len()`` of a ``list_pages`` page, whose ``limit``
    defaults to 100 and was passed 10000 here, so every repository with more
    than 10000 pages reported exactly 10000 — a plausible-looking number that
    never moves.
    """
    from sqlalchemy import func, select

    from repowise.core.persistence.crud.tombstoned_pages import live_page
    from repowise.core.persistence.models import Page

    # The pages the wiki holds, as `status` and the web UI count them.
    result = await session.execute(  # type: ignore[attr-defined]
        select(func.count()).select_from(Page).where(Page.repository_id == repo_id, live_page())
    )
    return int(result.scalar_one())


def _repowise_dir_check(repowise_dir: _DoctorPath) -> DoctorCheck:
    """Exists and writable, probed with a real file: os.access lies on Windows."""
    if not repowise_dir.exists():
        return _check(
            ".repowise/ directory",
            False,
            f"{repowise_dir} (run 'repowise init')",
            check_id="repowise-dir",
            fix="repowise init",
        )
    probe = repowise_dir / ".doctor-write-probe"
    try:
        probe.write_text("", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        return _check(
            ".repowise/ directory",
            False,
            f"{repowise_dir} is not writable ({exc.strerror or exc}); fix its permissions",
            check_id="repowise-dir",
        )
    return _check(".repowise/ directory", True, str(repowise_dir), check_id="repowise-dir")


def _autosync_hook_check(repo_path: _DoctorPath) -> DoctorCheck:
    """Report the sync hooks through hooks.status, which asks git for the
    real hooks directory, so worktrees and core.hooksPath read correctly.

    Never a fail: init installs them by default and ``--no-hook`` opts out, so
    a missing hook is a warn naming the command that turns auto-sync on. The
    row keeps its post-commit name and id; a post-commit block whose
    post-merge or post-rewrite sibling is missing is a warn too."""
    name, check_id = "Post-commit hook", "post-commit-hook"
    try:
        from repowise.cli.hooks import status as _hook_status

        state = _hook_status(repo_path)
    except Exception as exc:
        detail = f"could not read hook state ({exc})"
        return _check(name, True, detail, check_id=check_id, warn=True)
    if state.startswith("installed") and "not set up;" in state:
        # Commits sync, but a pull, merge or rebase leaves the index behind.
        return _check(name, True, state, check_id=check_id, warn=True, fix="repowise hook install")
    if state.startswith("installed"):
        return _check(name, True, state, check_id=check_id)
    if state == "not installed":
        return _check(
            name,
            True,
            "not installed; the index updates only when you run 'repowise update' "
            "('repowise hook install' turns auto-sync on)",
            check_id=check_id,
            warn=True,
            fix="repowise hook install",
        )
    if state.startswith("not installed ("):
        return _check(name, True, state, check_id=check_id, warn=True, fix="repowise hook install")
    # "not a git repository" is already the git row's fail; "unreadable" is not.
    return _check(name, True, state, check_id=check_id, warn=state == "unreadable")


def _attribution_notes_check(repo_path: _DoctorPath) -> DoctorCheck | None:
    """At ``attribution.capture: notes``, whether notes travel with the repo.

    None at every other level. Notes reach teammates only through a fetch
    refspec and an explicit push, and survive a rebase only via
    ``notes.rewriteRef``; without them coverage is silently low elsewhere.
    """
    name, check_id = "Attribution notes", "attribution-notes"
    try:
        from repowise.core.attribution import load_attribution_settings

        if load_attribution_settings(repo_path).capture != "notes":
            return None
        from repowise.core.edit_capture.notes import FETCH_REFSPEC, NOTES_REF, refspec_status

        status = refspec_status(_DoctorPath(repo_path))
    except OSError as exc:
        detail = f"could not read git config ({exc})"
        return _check(name, True, detail, check_id=check_id, warn=True)
    if not status["remote"]:
        return _check(
            name, True, "no origin remote, so notes stay on this machine", check_id=check_id
        )
    push = (
        "push refspec set" if status["push"] else f"share them with 'git push origin {NOTES_REF}'"
    )
    commands = []
    if not status["fetch"]:
        commands.append(f'git config --add remote.origin.fetch "{FETCH_REFSPEC}"')
    if not status["rewrite_ref"]:
        commands.append(f"git config --add notes.rewriteRef {NOTES_REF}")
    if commands:
        problems = [f"run '{c}'" for c in commands]
        # One command is the fix; two are listed in the detail instead.
        fix = commands[0] if len(commands) == 1 else None
        return _check(name, False, "; ".join([*problems, push]), check_id=check_id, fix=fix)
    return _check(name, True, f"fetch refspec and notes.rewriteRef set; {push}", check_id=check_id)


def _env_repo_covers(repo_path: _DoctorPath) -> bool:
    """Whether the repo ``GIT_DIR`` / ``GIT_WORK_TREE`` name holds ``repo_path`` (#1931).

    A linked worktree or container can have a ``.git`` file the explicit-path
    constructor cannot follow. Without those variables ``Repo()`` searches up
    from the cwd, which says nothing about ``repo_path``.
    """
    if not (os.environ.get("GIT_DIR") or os.environ.get("GIT_WORK_TREE")):
        return False
    from repowise.core.git_repo import Repo

    found = Repo()
    try:
        work_tree = found.working_tree_dir
    finally:
        found.close()
    if work_tree is None:
        return False
    return _DoctorPath(repo_path).resolve().is_relative_to(_DoctorPath(work_tree).resolve())


def _git_check(repo_path: _DoctorPath) -> DoctorCheck:
    try:
        from git import InvalidGitRepositoryError, NoSuchPathError

        from repowise.core.git_repo import Repo

        try:
            Repo(repo_path, search_parent_directories=True).close()
        except (InvalidGitRepositoryError, NoSuchPathError):
            if not _env_repo_covers(repo_path):
                raise
        return _check("Git repository", True, str(repo_path), check_id="git-repository")
    except Exception:
        return _check("Git repository", False, "Not a git repo", check_id="git-repository")


def _hook_rows(repo_path: _DoctorPath) -> list[DoctorCheck]:
    # The post-commit hook is installed by init by default; not having it is a
    # choice (--no-hook), so its absence is informational, not a fail.
    rows = [_autosync_hook_check(repo_path)]
    notes = _attribution_notes_check(repo_path)
    if notes is not None:
        rows.append(notes)
    return rows


async def _count_pages(repo_path: _DoctorPath) -> int:
    from repowise.core.persistence import get_repository_by_path, get_session

    engine, sf = await open_store(repo_path)
    count = 0
    async with get_session(sf) as session:
        repo = await get_repository_by_path(session, str(repo_path))
        if repo:
            count = await _page_count(session, repo.id)
    await engine.dispose()
    return count


def _database_rows(ctx: CheckContext) -> list[DoctorCheck]:
    """Sets ``ctx.db_ok`` and ``ctx.page_count`` for the later groups."""
    probed = (ctx.repowise_dir / "wiki.db").exists() or db_configured()
    if not probed:
        return [
            _check("Database", False, "wiki.db not found", check_id="database", fix="repowise init")
        ]
    try:
        ctx.page_count = run_async(_count_pages(ctx.repo_path))
        ctx.db_ok = True
    except Exception as e:
        # The steps sit in the detail too: the table prints no fix.
        damage = damaged_index(e)
        detail, fix = (" ".join(damage), damage[1]) if damage else (str(e), None)
        return [_check("Database", False, detail, check_id="database", fix=fix)]
    return [_check("Database", True, f"{ctx.page_count} pages", check_id="database")]


#: Share of wiki.db's pages that may sit free before doctor suggests a VACUUM.
WIKI_DB_FREE_SHARE = 0.25


def _wiki_db_free_row(ctx: CheckContext) -> DoctorCheck | None:
    """A VACUUM suggestion when over a quarter of wiki.db is free pages.

    Deletes (pruned page versions, a re-index) leave pages SQLite reuses before
    it grows the file, so the file never shrinks by itself. Doctor never runs
    the VACUUM: it rewrites the whole file, needs that much free disk again,
    and blocks every other writer, open MCP sessions included, until it ends.
    ``None`` below the threshold, or when the index lives in another database.
    """
    db_path = ctx.repowise_dir / "wiki.db"
    if db_configured() or not db_path.is_file():
        return None
    import sqlite3

    try:
        page_size, pages, free = sqlite_page_counts(db_path)
    except (sqlite3.Error, OSError):
        return None
    if not pages or free / pages <= WIKI_DB_FREE_SHARE:
        return None
    # A percent-encoded URI carries any path through both shells' quoting
    # (no quote or ``$`` survives encoding); ``mode=rw`` never creates a file.
    uri = f"{db_path.resolve().as_uri()}?mode=rw"
    fix = f"python -c \"import sqlite3; sqlite3.connect('{uri}', uri=True).execute('VACUUM')\""
    mb = 1024 * 1024
    # The table prints only the detail, so the command is in it as well.
    detail = (
        f"{free * page_size / mb:.0f} MB of {pages * page_size / mb:.0f} MB is free space "
        f"({free / pages:.0%}). To give it back, close every repowise process (MCP "
        "sessions, serve, an update), have free disk the size of the file, and run: "
        f"{fix}"
    )
    return _check(
        "wiki.db free space",
        True,
        detail,
        check_id="wiki-db-free-space",
        warn=True,
        fix=fix,
        data={"free_bytes": free * page_size, "file_bytes": pages * page_size},
    )


def _vector_store_readable(store_dir: _DoctorPath) -> bool:
    """Whether every segment the manifest names loads."""
    from repowise.core.persistence.vector_store.numpy_store import NumpyVectorStore
    from repowise.core.providers.embedding.base import MockEmbedder

    try:
        NumpyVectorStore(store_dir, MockEmbedder(), refuse_legacy=False)._refresh()
    except Exception:
        return False
    return True


def _legacy_vector_store_row(ctx: CheckContext) -> DoctorCheck | None:
    """The LanceDB store from before 0.63, once ``.repowise/vectors`` replaced it.

    Converted by 0.63 or rebuilt by ``reindex``, it is never read again, so
    doctor offers to delete it, and deletes it only under ``--repair``.
    ``None`` while it is still the only copy: the vector store row then says
    to run ``repowise reindex``.
    """
    from repowise.core.persistence.database import LANCEDB_DIRNAME, VECTORS_DIRNAME
    from repowise.core.persistence.vector_store.numpy_store import read_vector_manifest

    legacy = ctx.repowise_dir / LANCEDB_DIRNAME
    if not legacy.is_dir():
        return None
    manifest = read_vector_manifest(ctx.repowise_dir / VECTORS_DIRNAME)
    if not manifest:
        return None
    if not _vector_store_readable(ctx.repowise_dir / VECTORS_DIRNAME):
        # The new store is damaged: keep the old one until a reindex replaces it.
        return None
    size = directory_bytes(legacy)
    ctx.legacy_vector_dir = legacy
    return _check(
        "Old vector store",
        True,
        f".repowise/{LANCEDB_DIRNAME} ({size / (1024 * 1024):.0f} MB) is from before 0.63 "
        f"and no longer read (.repowise/{VECTORS_DIRNAME} replaced it). "
        "`repowise doctor --repair` deletes it",
        check_id="legacy-vector-store",
        warn=True,
        fix="repowise doctor --repair",
        data={"path": str(legacy), "bytes": size},
    )


def _state_row(ctx: CheckContext) -> DoctorCheck:
    result = read_state(ctx.repo_path)
    ctx.state = result.state
    ctx.state_ok = result.status == "ok"
    if result.status == "ok":
        detail = f"last_sync: {(ctx.state.get('last_sync_commit') or '—')[:8]}"
    elif result.status == "missing":
        detail = "missing"
    elif result.status == "empty":
        detail = "Not found or empty"
    else:
        state_path = ctx.repowise_dir / "state.json"
        detail = f"unreadable: {state_path}: {result.error}"
    return _check(
        "state.json",
        ctx.state_ok,
        detail,
        check_id="state-json",
        fix=None if ctx.state_ok else "repowise init",
    )


def _index_freshness_row(repo_path: _DoctorPath, state: dict) -> DoctorCheck | None:
    """Whether the index still describes HEAD, as the web Setup page judges it.

    HEAD is read from the ref files, so a quick run spawns nothing while the
    two agree; git is asked only once they differ, to tell a commit HEAD moved
    past from one this history no longer has (a rebase, a reset, another
    clone's state.json). ``None`` without both commits: the git and state.json
    rows already cover those.
    """
    from repowise.core.git_head import read_head_commit
    from repowise.core.index_freshness import commit_state, indexed_commit_missing

    name, check_id = "Index freshness", "index-freshness"
    indexed = state.get("last_sync_commit")
    live = read_head_commit(repo_path)
    if not indexed or not live:
        return None
    if commit_state(indexed, live) == "up_to_date":
        return _check(name, True, f"indexed at HEAD ({live[:8]})", check_id=check_id)
    if indexed_commit_missing(repo_path, indexed, live):
        return _check(
            name,
            True,
            f"indexed at {indexed[:8]}, which is no longer in this repository's history; "
            "the next 'repowise update' rebuilds the index",
            check_id=check_id,
            warn=True,
            fix="repowise update",
        )
    return _check(
        name,
        True,
        f"indexed at {indexed[:8]}; HEAD has moved on to {live[:8]}",
        check_id=check_id,
        warn=True,
        fix="repowise update",
    )


def _update_lock_row(repo_path: _DoctorPath) -> DoctorCheck | None:
    """A live update holding the lock past the suspect age, worded as ``update`` words it."""
    from repowise.core.update_lock import stuck_update_line

    detail = stuck_update_line(repo_path)
    if detail is None:
        return None
    return _check("Update lock", True, detail, check_id="update-lock", warn=True)


def _owed_repair_row(repo_path: _DoctorPath, state: dict) -> DoctorCheck | None:
    """A commit range an update could not store whole, which HEAD alone does not show."""
    from repowise.core.pipeline.incremental.repair import owed_repair_line

    detail = owed_repair_line(state, repo_path)
    if detail is None:
        return None
    # The table prints no fix, so the command is in the detail too.
    fix = detail.split("`")[1]
    return _check("Unfinished update", True, detail, check_id="unfinished-update", warn=True, fix=fix)


def _store_format_row(repo_path: _DoctorPath) -> DoctorCheck:
    """Does this store predate a capability the current build offers?

    A REINDEX_RECOMMENDED migration never auto-runs, so doctor is where an
    un-upgraded store learns a re-index is available. Reported WARN, not FAIL:
    the store works degraded, it is not broken, and failing every pre-upgrade
    store's doctor run would cry wolf. The row carries the exact command so it
    is actionable even after the once-per-store update nag was suppressed.
    """
    name, check_id = "Store format", "store-format"
    try:
        from repowise.cli.upgrade import assess_store

        verdict = assess_store(repo_path)
        if verdict.reindex_recommended and verdict.reindex_command:
            notice = verdict.user_notice or "A re-index adds new capabilities."
            return _check(
                name,
                True,
                f"{notice} Run: {verdict.reindex_command}",
                check_id=check_id,
                warn=True,
                fix=verdict.reindex_command,
            )
        if verdict.rebuilds_wiki:
            # Owed until an update rebuilds the wiki; a model wiki waits on the cost question.
            return _check(
                name,
                True,
                "The wiki is due a one-time rebuild for this release. Run: repowise update --yes",
                check_id=check_id,
                warn=True,
                fix="repowise update --yes",
            )
        return _check(name, True, "Current", check_id=check_id)
    except Exception as e:
        return _check(name, True, f"Could not check: {e}", check_id=check_id, warn=True)


def _oversize_source_rows(repo_path: _DoctorPath) -> list[DoctorCheck]:
    """One row naming the source files ingestion drops on size (#5415).

    A file excluded at ingestion leaves no index row, so no other check here can
    see it: the repo reported healthy while its largest classes were absent from
    every search and every answer. The verdict comes from ``size_verdict``, the
    same rule that dropped them, so this row cannot drift from the exclusion.

    A warning rather than a failure: dropping a 12 MB generated file is correct,
    and the point is that the user is told which files it happened to.
    """
    import subprocess

    from repowise.core.ingestion.traverser import size_verdict

    try:
        listed = subprocess.run(
            # Untracked, unignored files too: ingestion walks them as well.
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=repo_path,
            capture_output=True,
            check=True,
        ).stdout.decode("utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError):
        return []

    skipped: list[tuple[str, int]] = []
    for rel in filter(None, listed.split("\0")):
        abs_path = repo_path / rel
        try:
            size = abs_path.stat().st_size
        except OSError:
            continue
        verdict = size_verdict(abs_path, size)
        if verdict is not None and verdict.is_source:
            skipped.append((rel, size))

    if not skipped:
        return []
    skipped.sort(key=lambda item: -item[1])
    shown = ", ".join(f"{rel} ({size // 1024:,} KB)" for rel, size in skipped[:5])
    more = "" if len(skipped) <= 5 else f", and {len(skipped) - 5} more"
    return [
        _check(
            "Oversize sources",
            True,
            f"{len(skipped)} source file(s) exceed the ingestion size ceiling, so "
            f"they have no symbols and no pages: {shown}{more}. Split them or raise "
            "the ceiling.",
            check_id="oversize-sources",
            warn=True,
        )
    ]


def _runtime_grammar_rows(repo_path: _DoctorPath) -> list[DoctorCheck]:
    """One row per runtime-downloaded grammar the repo needs, read from the cache only."""
    from repowise.core.ingestion.parser.grammars import (
        EMBEDDED_RUNTIME_GRAMMARS,
        downloads_grammar_at_runtime,
    )

    counts = _runtime_grammar_file_counts(repo_path)
    rows = [
        _runtime_grammar_row(tag, f"{count:,} files would index without symbols")
        for tag, count in sorted(counts.items())
        if downloads_grammar_at_runtime(tag)
    ]
    for grammar, languages in sorted(EMBEDDED_RUNTIME_GRAMMARS.items()):
        count = sum(counts.get(tag, 0) for tag in languages)
        if count:
            rows.append(
                _runtime_grammar_row(
                    grammar,
                    f"string-literal {grammar.upper()} queries in up to {count:,} files "
                    "would be skipped",
                    certain=False,
                )
            )
    return rows


def _runtime_grammar_file_counts(repo_path: _DoctorPath) -> dict[str, int]:
    """Files per language whose grammar, or embedded query grammar, downloads at runtime."""
    import subprocess

    from repowise.core.ingestion.languages.registry import REGISTRY
    from repowise.core.ingestion.parser.grammars import (
        EMBEDDED_RUNTIME_GRAMMARS,
        downloads_grammar_at_runtime,
    )

    embedding = {tag for languages in EMBEDDED_RUNTIME_GRAMMARS.values() for tag in languages}
    by_ext = {
        ext: tag
        for ext, tag in REGISTRY.all_extensions().items()
        if downloads_grammar_at_runtime(tag) or tag in embedding
    }
    try:
        listed = subprocess.run(
            # Untracked, unignored files too: ingestion walks them as well.
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=repo_path,
            capture_output=True,
            check=True,
        ).stdout.decode("utf-8", errors="replace")
    except (OSError, subprocess.CalledProcessError):
        return {}
    counts: dict[str, int] = {}
    for path in filter(None, listed.split("\0")):
        tag = by_ext.get(os.path.splitext(path)[1].lower())
        if tag:
            counts[tag] = counts.get(tag, 0) + 1
    return counts


def _runtime_grammar_row(tag: str, loss: str, *, certain: bool = True) -> DoctorCheck:
    """Whether *tag*'s grammar is cached, and what is lost while it is not.

    An uncertain loss (a file may not use the grammar at all) warns, not fails.
    """
    from repowise.core.ingestion.languages.registry import REGISTRY
    from repowise.core.ingestion.parser.grammars import grammar_pack_mismatch, runtime_grammar_cache

    spec = REGISTRY.get(tag)
    name = f"{spec.display_name if spec else tag.upper()} grammar"
    check_id = f"grammar-{tag.lower().replace('_', '-')}"
    try:
        cached, cache_dir = runtime_grammar_cache(tag)
        mismatch = grammar_pack_mismatch()
    except Exception as exc:
        return _check(name, False, f"could not read the grammar cache ({exc})", check_id=check_id)
    if cached:
        return _check(name, True, f"cached in {cache_dir}", check_id=check_id)
    return _check(
        name,
        not certain,
        f"not downloaded; {loss}. {mismatch}"
        if mismatch
        else f"not downloaded; {loss}. "
        "Re-run 'repowise init' with network access, or stage a cache with "
        "'repowise grammars fetch <dir>' and set REPOWISE_GRAMMAR_DIR to it",
        check_id=check_id,
        warn=not certain,
    )


def core_checks(ctx: CheckContext) -> list[DoctorCheck]:
    """Checks 1-4b, in order. Fills the database and state fields of *ctx*."""
    checks = [_git_check(ctx.repo_path)]
    # The MCP server refuses to start on a .repowise/ it cannot write, so an
    # existence-only row would say OK for the one state that fails every call.
    checks.append(_repowise_dir_check(ctx.repowise_dir))
    checks.extend(_hook_rows(ctx.repo_path))
    checks.extend(settings_rows(ctx))
    checks.extend(_database_rows(ctx))
    if ctx.db_ok:
        free_space = _wiki_db_free_row(ctx)
        if free_space is not None:
            checks.append(free_space)
    legacy_vectors = _legacy_vector_store_row(ctx)
    if legacy_vectors is not None:
        checks.append(legacy_vectors)
    checks.append(_state_row(ctx))
    if ctx.state_ok:
        freshness = _index_freshness_row(ctx.repo_path, ctx.state)
        if freshness is not None:
            ctx.index_behind = freshness.level == "warn"
            checks.append(freshness)
        owed = _owed_repair_row(ctx.repo_path, ctx.state)
        if owed is not None:
            checks.append(owed)
        checks.append(_store_format_row(ctx.repo_path))
    stuck = _update_lock_row(ctx.repo_path)
    if stuck is not None:
        checks.append(stuck)
    checks.extend(_runtime_grammar_rows(ctx.repo_path))
    checks.extend(_oversize_source_rows(ctx.repo_path))
    return checks
