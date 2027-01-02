"""``repowise status`` — show sync state and page counts."""

from __future__ import annotations

import logging
import subprocess
from datetime import UTC
from pathlib import Path
from typing import Any

import click
from rich.markup import escape
from rich.table import Table

from repowise.cli.commands.config_cmd import suggested_for, suggested_line
from repowise.cli.helpers import (
    CommandTarget,
    console,
    db_configured,
    get_db_url_for_repo,
    get_repowise_dir,
    load_config,
    load_state,
    reconcile_schema_best_effort,
    resolve_command_target,
    run_async,
)
from repowise.cli.output import emit_json, format_option, notice_console
from repowise.cli.ui.brand import format_bytes
from repowise.cli.ui.mode_names import (
    INDEX_ONLY,
    commit_cap_label,
    mode_label,
    pages,
    scope_line,
)
from repowise.cli.ui.subscription import upgrade_route
from repowise.core.damaged_index import damaged_index
from repowise.core.decision_lanes import lanes_label, pending_decision_lanes
from repowise.core.docs_mode import resolve_docs_mode
from repowise.core.fs_walk import UnlistableDirectoryError
from repowise.core.fsutils import directory_bytes
from repowise.core.index_scope import (
    answers_upgrade_line,
    fast_to_full_command,
    model_command,
    resolve_index_scope,
    upgrade_command,
)
from repowise.core.update_lock import stuck_update_line

# ---------------------------------------------------------------------------
# Workspace status
# ---------------------------------------------------------------------------


def _query_repo_counts(repo_path: Path) -> tuple[int, int]:
    """Return ``(file_count, symbol_count)`` from a repo's DB."""

    async def _query() -> tuple[int, int]:
        from sqlalchemy import select as sa_select

        from repowise.core.persistence import (
            create_engine,
            create_session_factory,
            get_session,
        )
        from repowise.core.persistence.crud import count_files, count_symbols
        from repowise.core.persistence.models import Repository

        url = get_db_url_for_repo(repo_path)
        # Without this a store one repowise older reports 0 files / 0 pages:
        # the `no such column` is swallowed by the caller's except.
        await reconcile_schema_best_effort(url)
        engine = create_engine(url)
        sf = create_session_factory(engine)

        try:
            async with get_session(sf) as session:
                repo_result = await session.execute(
                    sa_select(Repository.id).where(Repository.local_path == str(repo_path))
                )
                repo_id = repo_result.scalar_one_or_none()
                if repo_id is None:
                    return 0, 0

                return (
                    await count_files(session, repo_id),
                    await count_symbols(session, repo_id),
                )
        finally:
            await engine.dispose()

    db_path = get_repowise_dir(repo_path) / "wiki.db"
    if not db_path.exists() and not db_configured():
        return 0, 0
    try:
        return run_async(_query())
    except Exception:
        return 0, 0


def _query_repo_summary(repo_path: Path, limit: int) -> tuple[int, int, int, list[str]] | None:
    """Return ``(files, symbols, hotspots, entry_points)`` from a repo's DB.

    At most *limit* entry points, programs first. None without an index that can be read.
    """
    from repowise.core.entries.model import PROGRAM
    from repowise.core.entries.store import load_entries
    from repowise.core.persistence.crud import count_files, count_symbols
    from repowise.core.persistence.crud.repository import read_repo_store
    from repowise.server.services.hotspots import count_hotspots

    async def _read(session: Any, repo: Any) -> tuple[int, int, int, list[str]]:
        listed = await load_entries(session, repo.id)
        entries = sorted(listed.entries if listed else (), key=lambda e: e.kind != PROGRAM)
        names = dict.fromkeys(
            e.name if e.name == e.file else f"{e.name} ({e.file})" for e in entries
        )
        return (
            await count_files(session, repo.id),
            await count_symbols(session, repo.id),
            await count_hotspots(session, repo.id),
            list(names)[:limit],
        )

    try:
        return read_repo_store(repo_path, _read)
    except Exception as exc:
        logging.getLogger(__name__).warning("Could not read the index of %s: %s", repo_path, exc)
        return None


def _query_git_history_file_count(repo_path: Path) -> int | None:
    """Return the live number of indexed files with git history, if readable.

    Counts the population the stored denominator counts, the code files the
    Git indexer measured. ``history_only`` rows (docs, configs) carry commit
    counts too, but are outside it.
    """

    async def _query() -> int:
        from sqlalchemy import func as sa_func
        from sqlalchemy import select as sa_select

        from repowise.core.persistence import (
            create_engine,
            create_session_factory,
            get_session,
        )
        from repowise.core.persistence.crud import code_file_rows
        from repowise.core.persistence.models import GitMetadata, Repository

        url = get_db_url_for_repo(repo_path)
        await reconcile_schema_best_effort(url)
        engine = create_engine(url)
        sf = create_session_factory(engine)
        try:
            async with get_session(sf) as session:
                repo_result = await session.execute(
                    sa_select(Repository.id).where(Repository.local_path == str(repo_path))
                )
                repo_id = repo_result.scalar_one_or_none()
                if repo_id is None:
                    return 0
                result = await session.execute(
                    sa_select(sa_func.count())
                    .select_from(GitMetadata)
                    .where(code_file_rows(repo_id), GitMetadata.commit_count_total > 0)
                )
                return int(result.scalar_one() or 0)
        finally:
            await engine.dispose()

    db_path = get_repowise_dir(repo_path) / "wiki.db"
    if not db_path.exists() and not db_configured():
        return None
    try:
        return run_async(_query())
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "Could not read live Git history coverage for %s: %s", repo_path, exc
        )
        return None


def _refresh_git_history_coverage(
    scope: dict[str, Any], live_count: int | None
) -> bool | None:
    """Replace stored coverage when readable; None means live coverage is unavailable."""
    coverage = scope.get("git_history_coverage")
    if not isinstance(coverage, dict):
        return False
    if live_count is None:
        return None

    count_key = next(
        (key for key in ("files_with_history", "files_measured", "files_indexed") if key in coverage),
        None,
    )
    if count_key is None:
        return False
    stored_count = coverage[count_key]
    coverage[count_key] = live_count
    _raise_eligible(coverage, live_count)
    return (
        isinstance(stored_count, int)
        and not isinstance(stored_count, bool)
        and live_count < stored_count
    )


def _raise_eligible(coverage: dict[str, Any], live_count: int) -> None:
    """Every file with history is eligible: files added since the stamp raise
    both counts, never "21/17 files"."""
    for key in ("files_eligible", "eligible_files"):
        eligible = coverage.get(key)
        if isinstance(eligible, int) and not isinstance(eligible, bool) and live_count > eligible:
            coverage[key] = live_count


def _working_tree_file_count(repo_path: Path) -> int:
    """Documentable files in the checkout, without reading them.

    The count exists to catch an index that resolves almost none of the
    checkout (#1748's repro was 9 against 2,251), so only its order of
    magnitude matters. ``is_candidate_source_path`` applies the same path-shape
    filter the change sources use, and ``git ls-files`` lists the paths in one
    call. The traverser is exact but reads every file for its generated and
    size checks, which is tens of seconds on a large checkout, so it answers
    only when git cannot list the directory.
    """
    try:
        from repowise.core.analysis.git_cli import _git
        from repowise.core.ingestion import is_candidate_source_path

        listing = _git(
            ["ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            str(repo_path),
            check=False,
        )
        paths = [p for p in listing.split("\0") if p]
        if paths:
            return sum(1 for p in paths if is_candidate_source_path(p))
    except (OSError, subprocess.SubprocessError):
        pass

    from repowise.core.ingestion.traverser import FileTraverser

    return sum(1 for _ in FileTraverser(repo_path).traverse())


def _never_indexed(repo_path: Path, state: dict[str, Any]) -> bool:
    """Whether the store holds no index: ``security scan --history`` makes one to
    keep its findings in. An unfinished ``init`` is not that; it can be resumed."""
    from repowise.cli.helpers import open_index

    if _incomplete_index(repo_path, state) is not None:
        return False

    async def _query() -> bool:
        from sqlalchemy import select as sa_select

        from repowise.core.persistence import get_session
        from repowise.core.persistence.models import GraphNode, Page, Repository

        async with open_index(repo_path) as sessions:
            if sessions is None:
                return False
            async with get_session(sessions) as session:
                for table in (GraphNode, Page):
                    rows = sa_select(table.id).join(
                        Repository, Repository.id == table.repository_id
                    )
                    here = rows.where(Repository.local_path == str(repo_path)).limit(1)
                    if (await session.execute(here)).first() is not None:
                        return False
                return True

    try:
        return run_async(_query())
    except Exception as exc:  # the readers below say what is wrong with it
        if damaged_index(exc):
            raise
        return False


def _mapping_report(repo_path: Path) -> dict[str, Any]:
    """Compare the index's file rows against the checkout they should describe.

    The row-exists check this replaces did not catch #1748. In their repro the
    ``Repository`` row resolved correctly — that is the same lookup
    :func:`_query_page_count` goes through, and it is how ``status`` managed to
    print ``indexed: true`` with a correct ``last_sync_commit`` at all. The
    divergence was one level down, between the repository row and the file rows
    hanging off it: 9 files resolved through the identity ingestion uses, against
    a working tree of 2,251. So the cheap check that actually fires is the
    comparison of the two counts, which is what this returns.

    Keys, per the fields #1748 asks for:
      ``indexed_files``  file rows for this repository id
      ``working_tree_files``  documentable files the checkout holds now
      (from git's listing; the traverser answers when git cannot)
      ``mapping_valid``  False when the index cannot describe this checkout
      ``reason``  why, for the JSON consumer and the table's status column
    """

    async def _query() -> dict[str, Any]:
        from sqlalchemy import func as sa_func
        from sqlalchemy import select as sa_select

        from repowise.core.persistence import (
            create_engine,
            create_session_factory,
            get_session,
        )
        from repowise.core.persistence.models import GraphNode, Repository

        url = get_db_url_for_repo(repo_path)
        await reconcile_schema_best_effort(url)
        engine = create_engine(url)
        sf = create_session_factory(engine)
        try:
            async with get_session(sf) as session:
                row = await session.execute(
                    sa_select(Repository.id, Repository.name, Repository.local_path).where(
                        Repository.local_path == str(repo_path)
                    )
                )
                found = row.first()
                if found is None:
                    return {
                        "repository_id": None,
                        "indexed_root": None,
                        "indexed_files": 0,
                        "working_tree_files": None,
                        "mapping_valid": False,
                        "reason": "no repository row resolves this checkout",
                    }
                repo_id, repo_name, indexed_root = found
                count = await session.execute(
                    sa_select(sa_func.count())
                    .select_from(GraphNode)
                    .where(GraphNode.repository_id == repo_id, GraphNode.node_type == "file")
                )
                return {
                    "repository_id": repo_id,
                    "repository_name": repo_name,
                    "indexed_root": indexed_root,
                    "indexed_files": int(count.scalar_one() or 0),
                    "working_tree_files": None,
                    "mapping_valid": True,
                    "reason": None,
                }
        finally:
            await engine.dispose()

    db_path = get_repowise_dir(repo_path) / "wiki.db"
    if not db_path.exists() and not db_configured():
        if get_repowise_dir(repo_path).exists():
            # A store directory with no database in it is a partial or stale
            # init. The caller reads ``indexed`` off the directory's existence
            # alone, so calling the mapping valid here would carry that reading
            # through as healthy.
            return {
                "repository_id": None,
                "indexed_root": None,
                "indexed_files": 0,
                "working_tree_files": None,
                "mapping_valid": False,
                "reason": "index database is missing",
            }
        # Nothing indexed to diverge from; a checkout with no store at all is
        # not a broken mapping.
        return {
            "repository_id": None,
            "indexed_root": None,
            "indexed_files": 0,
            "working_tree_files": None,
            "mapping_valid": True,
            "reason": None,
        }
    try:
        report = run_async(_query())
    except Exception as exc:  # a store that will not open cannot describe the tree
        if damaged_index(exc):
            raise
        return {
            "repository_id": None,
            "indexed_root": None,
            "indexed_files": 0,
            "working_tree_files": None,
            "mapping_valid": False,
            "reason": f"index could not be read: {type(exc).__name__}",
        }

    # The count that actually catches the reported failure, from git's listing
    # rather than a walk: the comparison below needs the right order of
    # magnitude, and the full traversal reads every file for its generated and
    # size checks, which is tens of seconds on a large checkout and ran on
    # every ``status`` call. The paths only a content read can classify (a
    # generated banner) or a ``.repowiseIgnore`` entry can drop sit far inside
    # the fourfold margin.
    if report["mapping_valid"]:
        try:
            report["working_tree_files"] = _working_tree_file_count(repo_path)
        except UnlistableDirectoryError:
            raise
        except Exception as exc:
            report["reason"] = f"working tree could not be walked: {type(exc).__name__}"
            return report

        indexed = report["indexed_files"]
        tree = report["working_tree_files"] or 0
        if indexed == 0 and tree == 0:
            report["mapping_valid"] = True
        elif indexed == 0:
            report["mapping_valid"] = False
            report["reason"] = (
                f"the index holds no file rows for this repository, but the "
                f"checkout has {tree:,}"
            )
        elif tree and indexed * 4 < tree:
            # A wide margin on purpose: an index legitimately lags the tree, and
            # a tight ratio would report every mid-edit tree as broken. #1748's
            # repro was 9 against 2,251, which is three orders of magnitude, so
            # anything near parity is deliberately left alone.
            report["mapping_valid"] = False
            report["reason"] = (
                f"only {indexed:,} of {tree:,} files in the checkout resolve "
                f"through the index's repository identity"
            )

    return report


def _answers_line(repo_path: Path, scope: dict[str, Any]) -> str | None:
    """The shared upgrade line for an index no model wrote prose for, else None.

    Probes for a signed-in agent CLI only when there is something to upgrade.
    """
    if answers_upgrade_line(scope) is None:
        return None
    return answers_upgrade_line(scope, upgrade_route(repo_path))


def _query_page_count(repo_path: Path) -> int:
    """Return the number of wiki pages a repo holds (tombstones left out, as
    the Docs tree and Overview count them), or 0."""

    async def _query() -> int:
        from sqlalchemy import func as sa_func
        from sqlalchemy import select as sa_select

        from repowise.core.persistence import (
            create_engine,
            create_session_factory,
            get_session,
        )
        from repowise.core.persistence.crud.tombstoned_pages import live_page
        from repowise.core.persistence.models import Page, Repository

        url = get_db_url_for_repo(repo_path)
        await reconcile_schema_best_effort(url)
        engine = create_engine(url)
        sf = create_session_factory(engine)
        try:
            async with get_session(sf) as session:
                repo_result = await session.execute(
                    sa_select(Repository.id).where(Repository.local_path == str(repo_path))
                )
                repo_id = repo_result.scalar_one_or_none()
                if repo_id is None:
                    return 0
                count_result = await session.execute(
                    sa_select(sa_func.count())
                    .select_from(Page)
                    .where(Page.repository_id == repo_id, live_page())
                )
                return int(count_result.scalar_one() or 0)
        finally:
            await engine.dispose()

    db_path = get_repowise_dir(repo_path) / "wiki.db"
    if not db_path.exists() and not db_configured():
        return 0
    try:
        return run_async(_query())
    except Exception:
        return 0


async def _query_pages(repo_path: Path) -> tuple[dict[str, int], int]:
    """Row counts per page type and total page tokens for *repo_path*.

    Document sections are among the counts but not the tokens: they serve
    search and are no wiki pages.
    """
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_repository_by_path,
        get_session,
    )

    url = get_db_url_for_repo(repo_path)
    await reconcile_schema_best_effort(url)
    engine = create_engine(url)
    sf = create_session_factory(engine)

    counts: dict[str, int] = {}
    total_tokens = 0
    try:
        async with get_session(sf) as session:
            repo = await get_repository_by_path(session, str(repo_path))
            if repo is None:
                return counts, total_tokens
            # Aggregated in SQL rather than by counting a fetched list. This
            # read `list_pages(..., limit=10000)`, and `list_pages` is the
            # paginated listing helper whose limit defaults to 100 — so the
            # per-type table stopped at exactly 10000 pages and the token total
            # with it, while the header above printed the true count from a
            # different query. A wiki over the cap disagreed with itself.
            from sqlalchemy import func, select

            from repowise.core.persistence.crud.tombstoned_pages import (
                SEARCH_ONLY_PAGE_TYPE,
                TOMBSTONE,
            )
            from repowise.core.persistence.models import Page

            rows = await session.execute(
                select(
                    Page.page_type,
                    func.count(),
                    func.sum(func.coalesce(Page.input_tokens, 0)),
                    func.sum(func.coalesce(Page.output_tokens, 0)),
                )
                .where(
                    Page.repository_id == repo.id,
                    Page.freshness_status != TOMBSTONE,
                )
                .group_by(Page.page_type)
            )
            for page_type, count, in_tokens, out_tokens in rows.all():
                counts[page_type] = counts.get(page_type, 0) + count
                if page_type != SEARCH_ONLY_PAGE_TYPE:
                    total_tokens += int(in_tokens or 0) + int(out_tokens or 0)
    finally:
        await engine.dispose()
    return counts, total_tokens


def _query_health(repo_path: Path) -> dict | None:
    """Health figures for ``repowise status``, or ``None`` when there are none.

    Split from :func:`_query_health_line` so the json mode reports the numbers
    rather than a string with rich markup in it.
    """
    db_path = get_repowise_dir(repo_path) / "wiki.db"
    if not db_path.exists() and not db_configured():
        return None

    async def _q() -> dict | None:
        from repowise.core.analysis.health.scoring import hotspot_health
        from repowise.core.persistence import (
            create_engine,
            create_session_factory,
            get_session,
        )
        from repowise.core.persistence.crud import (
            get_health_metrics,
            get_health_summary,
            get_hotspot_file_paths,
            get_repository_by_path,
        )

        url = get_db_url_for_repo(repo_path)
        await reconcile_schema_best_effort(url)
        engine = create_engine(url)
        sf = create_session_factory(engine)
        try:
            async with get_session(sf) as session:
                repo = await get_repository_by_path(session, str(repo_path))
                if repo is None:
                    return None
                # Load the metrics once and hand them to the summary. Without
                # the ``metrics=`` handoff the summary reads the whole table
                # itself, so this function used to read it twice per
                # ``repowise status`` (and recompute the findings aggregate and
                # the worst-first sort twice with it).
                metrics = await get_health_metrics(session, repo.id)
                summary = await get_health_summary(session, repo.id, metrics=metrics)
                if summary["file_count"] == 0 and not summary.get("unanalysed_file_count"):
                    return None
                # Hotspot health from the one owner. This used to average the
                # top 25% of files by NLOC, which ranks size rather than churn;
                # it is the same wrong definition ``get_overview`` carried, so
                # the two agreed with each other and with no other surface.
                hotspot_paths = await get_hotspot_file_paths(session, repo.id)
                return {**summary, "hotspot_health": hotspot_health(metrics, hotspot_paths)}
        finally:
            await engine.dispose()

    try:
        return run_async(_q()) or None
    except Exception as exc:
        if damaged_index(exc):
            raise
        return None


def _query_health_line(repo_path: Path) -> str | None:
    """One-line health summary for ``repowise status``.

    Returns ``None`` when no health data exists yet so the caller can
    skip the line silently. Format matches plan §4 P4.10:

        Health: 7.4 (avg) · 6.2 (hotspots) · 2.1 (worst: payments/processor.ts)
    """
    data = _query_health(repo_path)
    if not data:
        return None
    if data["average_health"] is None:
        # Every file is in a language health has no dialect for.
        return (
            f"[bold]Health:[/bold] not analysed · {data['unanalysed_file_count']} files in "
            "languages health does not support yet"
        )
    worst_path = data["worst_performer_path"] or "n/a"
    worst_score = data["worst_performer_score"]
    from repowise.core.analysis.health.grading import (
        BAND_LABEL,
        BAND_TERMINAL_COLOR,
        analysed_note,
        format_score,
        headline_band,
    )

    worst_repr = format_score(worst_score) if worst_score is not None else "—"

    band = headline_band(data["average_health"], data.get("analysed_share"))
    if band is not None:
        band_color = BAND_TERMINAL_COLOR[band]
        band_part = f" [[{band_color}]{BAND_LABEL[band]}[/{band_color}]]"
    else:
        band_part = ""
    note = analysed_note(data["file_count"], data.get("unanalysed_file_count") or 0)
    note_part = f" · {note}" if note else ""
    # Maintainability and performance are co-surfaced pillars; show each when the
    # split has populated it (None on indexes that predate the relevant work).
    maint = data.get("maintainability_average")
    maint_part = f" · {format_score(maint)} (maintainability)" if maint is not None else ""
    # Performance leads with the causes worth fixing now (the honest signal);
    # the bounded /10 average trails in parens, never as a verification claim.
    perf = data.get("performance_average")
    causes = data.get("performance_causes")
    if perf is None or not causes:
        perf_part = ""
    elif not causes["production"]:
        perf_part = f" · no production perf causes ({format_score(perf)})"
    else:
        perf_part = (
            f" · {causes['now']} of {causes['production']} production perf causes "
            f"worth fixing now ({format_score(perf)})"
        )
    # ``None`` when the repo has no hotspot files, so the segment is dropped
    # rather than printing a 10.0 that would read as "your hotspots are
    # perfect" when there are none to score.
    hotspot = data.get("hotspot_health")
    hotspot_part = f"{format_score(hotspot)} (hotspots) · " if hotspot is not None else ""
    return (
        f"[bold]Health:[/bold] {format_score(data['average_health'])} (avg)"
        f"{band_part}{note_part} · "
        f"{hotspot_part}"
        f"{worst_repr} (worst: {worst_path})"
        f"{maint_part}"
        f"{perf_part}"
    )


def _latency_table(repo_path: Path) -> Table | None:
    """p50 and p90 per MCP tool from the local call log, or ``None`` without one."""
    from repowise.core.mcp_latency import latency_summary

    summary = latency_summary(repo_path)
    if not summary:
        return None
    table = Table(title="MCP Tool Latency")
    table.add_column("Tool", style="cyan")
    table.add_column("Calls", justify="right")
    table.add_column("p50", justify="right")
    table.add_column("p90", justify="right")
    for tool, row in summary.items():
        table.add_row(tool, str(row["calls"]), f"{row['p50']} ms", f"{row['p90']} ms")
    return table


def _rescore_pending(state: dict) -> list[str]:
    """Which stored results the next ``repowise update`` redoes for a newer analyzer."""
    from repowise.core.analysis.health import health_analyzer_changed
    from repowise.core.analysis.security.patterns import security_scanner_changed

    pending = ["health"] if health_analyzer_changed(state) else []
    return pending + (["security"] if security_scanner_changed(state) else [])


_RESCORE_LINES = {
    ("health",): "Health was scored by an older analyzer; the next repowise update re-scores it.",
    ("security",): (
        "Security findings came from an older scanner; the next repowise update rescans them."
    ),
    ("health", "security"): (
        "Health and security results came from an older analyzer and scanner; "
        "the next repowise update redoes both."
    ),
}


#: The resume command an interrupted ``init`` leaves for the user.
_RESUME_COMMAND = "repowise init --resume"


def _incomplete_index(repo_path: Path, state: dict) -> dict | None:
    """Why the index is unfinished, or ``None``.

    A live ``init`` holds its lock for the whole run. Without one, ``init``
    writes state.json last, with ``index_scope`` (and ``last_sync_commit`` in a
    git repo), so persisted graph rows without either are a run that stopped
    before it finished.
    """
    from datetime import datetime

    from repowise.core.update_lock import read_init_lock

    lock = read_init_lock(repo_path)
    if lock is not None:
        started = datetime.fromtimestamp(lock["started_at"], UTC).isoformat()
        return {"reason": "running", "started_at": started, "next_command": "repowise status"}
    finished = state.get("last_sync_commit") or "index_scope" in state
    if finished or not _query_repo_counts(repo_path)[0]:
        return None
    return {"reason": "interrupted", "next_command": _RESUME_COMMAND}


def _incomplete_line(incomplete: dict) -> str:
    """The "Next" line for an index that is still running or was interrupted."""
    command = f"[bold]{incomplete['next_command']}[/bold]"
    if incomplete["reason"] == "running":
        started = _format_relative_time(incomplete["started_at"])
        return (
            f"[bold]Next:[/bold] Index in progress (started {started}). "
            f"Wait for it to finish, then run {command}."
        )
    return f"[bold]Next:[/bold] Index incomplete (interrupted). Run {command}."


def _shows_upgrade_row(scope: dict) -> bool:
    """Whether the "Full upgrade" row says something the rest of status does not.

    A finished index built from code stores ``pending`` for the optional model
    run; the keyless note under the table already names that command, and a
    bare "pending" reads as unfinished work.
    """
    status = scope["upgrade"]["status"]
    if status in ("unknown", "not_applicable", "complete"):
        return False
    return not (status == "pending" and scope["content_provenance"] == "template")


def _load_actions(repo_path: Path) -> dict | None:
    """The stored next-actions view, or ``None``; only a damaged index raises."""
    try:
        from repowise.cli.commands.next_cmd import load_view

        # Every setup step, past the cap, so the running-system line finds its row.
        return load_view(repo_path, keep_setup=True)
    except Exception as exc:
        if damaged_index(exc):
            raise
        return None


def _next_actions_summary(view: dict | None) -> dict | None:
    """Counts only, for the json mode; ``repowise next --format json`` has the rows."""
    if view is None:
        return None
    return {
        "anchor": view.get("anchor"),
        **{
            name: {"total": h.get("total", 0), "by_tier": h.get("by_tier", {})}
            for name, h in view["horizons"].items()
        },
        "unavailable": sorted(view.get("unavailable") or {}),
        "setup": view.get("setup"),
    }


def _next_actions_lines(view: dict | None) -> list[str]:
    """The "Next" block: where things stand and the first thing worth doing."""
    if view is None:
        return []
    from repowise.cli.commands.next_cmd import default_horizon, render_title, sentence

    # The week's sentence names both windows when the week is quiet; the row
    # under it comes from whichever window ``repowise next`` would open on.
    lines = [f"[bold]Next:[/bold] {escape(sentence(view, 'week'))}"]
    horizon = default_horizon(view)
    top = next(
        (a for a in view["horizons"][horizon]["actions"] if a["tier"] in ("act_now", "plan")),
        None,
    )
    if top is not None:
        lines.append(f"  {render_title(top['title'])}")
        lines.append("  [dim]Run [bold]repowise next[/bold] for the list.[/dim]")
    return lines


def _setup_tail(repo_path: Path, view: dict | None) -> str | None:
    """The agent-pass offer, on the first status after the first agent call, once."""
    from repowise.core.analysis.actions.rules._text import plural
    from repowise.core.setup_state import read_setup_state, write_setup_state

    setup = (view or {}).get("setup") or {}
    if not setup.get("offer") or read_setup_state(repo_path).get("status_tail_shown"):
        return None
    write_setup_state(repo_path, status_tail_shown=True)
    from repowise.cli.commands.next_cmd import PROMPT_LINE

    return (
        f"[cyan]●[/cyan] {plural(setup['open'], 'setup step')} left. "
        f"Your agent can finish them: [bold]{PROMPT_LINE}[/bold]"
    )


def _evidence_freshness(repo_path: Path) -> dict | None:
    """The block ``doctor``'s evidence rows read; ``None`` without a store.

    A store that cannot be read says so under ``error`` (with ``fix`` for one
    an older repowise wrote), so it never reads like a repository with none.
    """
    from repowise.cli.commands._evidence_freshness import stored_freshness
    from repowise.cli.helpers import StaleIndexError
    from repowise.core.evidence.setup import UPDATE_COMMAND

    try:
        return stored_freshness(repo_path)
    except StaleIndexError as exc:
        return {"error": exc.message, "fix": UPDATE_COMMAND}
    except Exception as exc:  # the rest of status still answers
        return {"error": f"{type(exc).__name__}: {exc}", "fix": None}


def _format_relative_time(iso_timestamp: str | None) -> str:
    """Format an ISO 8601 timestamp as a relative time string."""
    if not iso_timestamp:
        return "-"
    try:
        from datetime import datetime

        dt = datetime.fromisoformat(iso_timestamp)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        now = datetime.now(UTC)
        delta = now - dt
        seconds = int(delta.total_seconds())
        if seconds < 60:
            return f"{seconds}s ago"
        if seconds < 3600:
            return f"{seconds // 60}m ago"
        if seconds < 86400:
            return f"{seconds // 3600}h ago"
        return f"{seconds // 86400}d ago"
    except Exception:
        return iso_timestamp[:10] if len(iso_timestamp) >= 10 else iso_timestamp


def _workspace_rows(target: CommandTarget) -> list[dict]:
    """One plain-data row per workspace repo, before any rendering.

    Split out so json mode reports the underlying values (a byte count, a
    boolean, a commit) rather than the table's cells, which carry rich markup
    and pre-formatted strings like ``3d ago``.

    Every row carries every key. An unindexed repo has nothing to report and
    leaves the measured fields ``None``, rather than omitting them and making
    each consumer branch on ``indexed`` before it may read a field.
    """
    from repowise.cli.commands._page_freshness import stale_page_count
    from repowise.cli.commands.update_cmd.workspace import index_left_ahead
    from repowise.core.pipeline.incremental.repair import owed_repair_line
    from repowise.core.workspace import check_repo_staleness
    from repowise.core.workspace.update import sync_workspace_state_from_disk

    ws_root = target.ws_root
    ws_config = target.ws_config
    assert ws_root is not None and ws_config is not None
    # A member updated on its own leaves the config behind its store.
    sync_workspace_state_from_disk(ws_root, ws_config, save_if_changed=False)

    rows: list[dict] = []
    for entry in ws_config.repos:
        abs_path = (ws_root / entry.path).resolve()
        repowise_dir = abs_path / ".repowise"
        row: dict = {
            "alias": entry.alias,
            "path": str(abs_path),
            "primary": entry.alias == ws_config.default_repo,
            "indexed": repowise_dir.exists(),
            "indexed_at": entry.indexed_at,
            "files": None,
            "symbols": None,
            "pages": None,
            "stale_pages": None,
            "docs_mode": None,
            "index_scope": None,
            "storage_bytes": None,
            "head": None,
            "stale": None,
            "commits_behind": None,
            "mapping_valid": None,
            "damage": None,
            "unfinished_update": None,
        }
        if not row["indexed"]:
            rows.append(row)
            continue

        file_count, symbol_count = _query_repo_counts(abs_path)
        page_count = _query_page_count(abs_path)
        stale_pages = run_async(stale_page_count(abs_path))
        is_stale, current_head, behind = check_repo_staleness(
            abs_path, entry.last_commit_at_index
        )
        repo_state = load_state(abs_path)
        mapping_valid, damage = _member_mapping(abs_path)
        unfinished_update = owed_repair_line(repo_state, abs_path)
        row.update(
            files=file_count,
            symbols=symbol_count,
            pages=page_count,
            stale_pages=stale_pages,
            docs_mode=resolve_docs_mode(repo_state),
            index_scope=resolve_index_scope(repo_state, {}),
            storage_bytes=directory_bytes(repowise_dir),
            head=current_head,
            stale=is_stale or index_left_ahead(repo_state) or unfinished_update is not None,
            commits_behind=behind,
            # False when the index cannot describe this checkout, even though
            # .repowise/ exists (issue #1748).
            mapping_valid=mapping_valid,
            damage=damage,
            unfinished_update=unfinished_update,
        )
        rows.append(row)
    return rows


def _member_mapping(repo_path: Path) -> tuple[bool, dict | None]:
    """One member's ``mapping_valid``, and what is wrong with its index file if it is damaged.

    A damaged member is a row, not the end of the run: the others still show.
    """
    from sqlalchemy.exc import DBAPIError

    try:
        return _mapping_report(repo_path)["mapping_valid"], None
    except DBAPIError as exc:
        damage = damaged_index(exc)
        if damage is None:
            raise
        return False, {"error": damage[0], "remedy": damage[1]}


def _workspace_status(target: CommandTarget, fmt: str = "table") -> None:
    """Show status for all repos in a workspace."""
    from repowise.core.analysis.health.rescore_due import coverage_unread

    ws_root = target.ws_root
    ws_config = target.ws_config
    if ws_root is None or ws_config is None:
        notice_console(fmt).print(
            "[yellow]No .repowise-workspace.yaml found. "
            "Run 'repowise init <workspace-dir>' first.[/yellow]"
        )
        if fmt == "json":
            emit_json({"workspace": None, "repos": []})
        return

    rows = _workspace_rows(target)

    if fmt == "json":
        emit_json(
            {
                "workspace": {
                    "name": ws_root.name,
                    "path": str(ws_root),
                    "default_repo": ws_config.default_repo,
                    "repo_count": len(rows),
                    "indexed_count": sum(1 for r in rows if r["indexed"]),
                    "stale_count": sum(1 for r in rows if r["stale"]),
                },
                "repos": rows,
            }
        )
        return

    table = Table(title=f"Workspace: {ws_root.name}")
    table.add_column("Repo", style="cyan", min_width=16)
    table.add_column("Files", justify="right")
    table.add_column("Symbols", justify="right")
    table.add_column("Documentation", justify="right")
    table.add_column("Storage", justify="right")
    table.add_column("Indexed", style="dim")
    table.add_column("HEAD", style="dim")
    table.add_column("Status")

    total_stale = 0
    no_docs: list[str] = []  # aliases with index but no generated pages

    for row in rows:
        label = row["alias"]
        if row["primary"]:
            label += " [bold](primary)[/bold]"

        if not row["indexed"]:
            table.add_row(label, "-", "-", "-", "-", "-", "-", "[yellow]not indexed[/yellow]")
            continue
        if row["damage"]:
            table.add_row(label, "-", "-", "-", "-", "-", "-", "[red]damaged index[/red]")
            continue

        page_count = row["pages"]
        docs_mode = row["docs_mode"]

        # One axis: who wrote the subsystem pages. `repowise generate` has a
        # model write the ones built from code.
        if page_count > 0:
            colour = "cyan" if docs_mode == "deterministic" else "green"
            docs_cell = (
                f"[{colour}]{pages(page_count)} · {mode_label(row['index_scope'])}[/{colour}]"
            )
        elif docs_mode == "none":
            docs_cell = f"[yellow]{INDEX_ONLY}[/yellow]"
            no_docs.append(row["alias"])
        else:
            docs_cell = "[yellow]0[/yellow]"
            no_docs.append(row["alias"])

        behind = row["commits_behind"]
        stale_pages = row.get("stale_pages")

        # Mapping validity is read before the count, because a broken mapping is
        # what makes the count small: #1748's repo rendered as "[yellow]empty"
        # on the strength of `files == 0`, which is the presentation the issue
        # objects to. A false verdict is not a quiet repo.
        if row.get("mapping_valid") is False:
            status = "[red]mapping broken[/red]"
        elif row["stale"] and behind > 0:
            status = f"[yellow]{behind} new commit(s)[/yellow]"
            total_stale += 1
        elif row["stale"] or row["files"] > 0:
            if row["stale"]:
                status, colour = "stale", "yellow"
                total_stale += 1
            else:
                status, colour = "up to date", "green"
                if stale_pages is None:
                    status += " · unknown stale pages"
                if row["head"] and coverage_unread(Path(row["path"])):
                    status += " · coverage waits for an update"
            if stale_pages is not None and stale_pages > 0:
                status += f" · {stale_pages} stale pages"
            status = f"[{colour}]{status}[/{colour}]"
        else:
            status = "[yellow]empty[/yellow]"

        table.add_row(
            label,
            str(row["files"]),
            f"{row['symbols']:,}",
            docs_cell,
            format_bytes(row["storage_bytes"]),
            _format_relative_time(row["indexed_at"]),
            (row["head"] or "-")[:7],
            status,
        )

    console.print(table)

    # Summary line
    indexed = sum(1 for r in rows if r["indexed"])
    summary = f"\n  {indexed}/{len(rows)} repos indexed. Default: {ws_config.default_repo}"
    if total_stale:
        summary += f". [yellow]{total_stale} stale[/yellow]"
    damaged = [r for r in rows if r["damage"]]
    if damaged:
        summary += f". [red]{len(damaged)} with a damaged index[/red]"
    broken = [r for r in rows if r.get("mapping_valid") is False and not r["damage"]]
    if broken:
        summary += f". [red]{len(broken)} with a broken path mapping[/red]"
    console.print(summary)
    for r in damaged:
        console.print(f"  [red]{r['alias']}[/red]: {escape(r['damage']['error'])}")
        console.print(f"    {escape(r['damage']['remedy'])}")

    for r in rows:
        if r["unfinished_update"]:
            console.print(f"  [yellow]{r['alias']}[/yellow]: {escape(r['unfinished_update'])}")

    # A count that disagrees with the checkout is the cheap preflight #1748 asks
    # for, and it is invisible in the row above: both numbers look fine on their
    # own. Print them side by side for anyone who has to act on it.
    for r in broken:
        console.print(
            f"  [red]{r['alias']}[/red]: only {r['files']:,} file(s) resolve through "
            f"the index; re-run [bold]repowise init {r['alias']}[/bold] to rebuild the "
            "repository identity"
        )

    # Honest "no docs" tip — print the exact remediation command so the
    # user never has to dig through docs to figure out what to do next.
    if no_docs:
        console.print()
        console.print(
            f"[yellow]Note:[/yellow] {len(no_docs)} repo(s) have no documentation: "
            f"[cyan]{', '.join(no_docs)}[/cyan]"
        )
        first = no_docs[0]
        console.print(
            f"  Run [bold]{fast_to_full_command(first)}[/bold] "
            "to build them (no key needed; a configured model writes them)."
        )


# ---------------------------------------------------------------------------
# CLI command
# ---------------------------------------------------------------------------


@click.command("status")
@click.argument("path", required=False, default=None)
@click.option(
    "--workspace",
    "-w",
    is_flag=True,
    default=False,
    help="Force workspace mode (show all repos in the workspace).",
)
@click.option(
    "--no-workspace",
    is_flag=True,
    default=False,
    help="Force single-repo mode even when invoked from a workspace.",
)
@format_option()
def status_command(path: str | None, workspace: bool, no_workspace: bool, fmt: str) -> None:
    """Show wiki sync state and page statistics.

    Auto-detects workspace mode when invoked from a workspace root.
    """
    notices = notice_console(fmt)

    target = resolve_command_target(
        path=path,
        workspace_flag=workspace,
        no_workspace_flag=no_workspace,
    )
    target.notice(notices, command="status")

    if target.is_workspace:
        _workspace_status(target, fmt)
        return

    repo_path = target.repo_path
    assert repo_path is not None
    repowise_dir = get_repowise_dir(repo_path)

    if not repowise_dir.exists():
        notices.print(
            "[yellow]No .repowise/ directory found. Run 'repowise init' first.[/yellow]"
        )
        if fmt == "json":
            emit_json({"repo": str(repo_path), "indexed": False})
        return

    state = load_state(repo_path)
    db_path = repowise_dir / "wiki.db"
    has_db = db_path.exists() or db_configured()
    if has_db and not state and _never_indexed(repo_path, state):
        notices.print("[yellow]No index yet. Run `repowise init`.[/yellow]")
        if fmt == "json":
            emit_json({"repo": str(repo_path), "indexed": False})
        return
    scope = resolve_index_scope(state, load_config(repo_path))
    storage_bytes = directory_bytes(repowise_dir)
    # Read first: a damaged index ends the run here, before a table that reads
    # healthy. Any other error is held until the state table is printed: on a
    # wiki.db whose schema predates the current models a reader should still get
    # the sync state that tells them the index is old.
    counts: dict[str, int] = {}
    total_db_tokens = 0
    page_query_error: Exception | None = None
    if has_db:
        try:
            counts, total_db_tokens = run_async(_query_pages(repo_path))
        except Exception as exc:
            if fmt == "json" or damaged_index(exc):
                raise
            page_query_error = exc
    from repowise.core.persistence.crud.tombstoned_pages import SEARCH_ONLY_PAGE_TYPE

    # Sections alone are still a store that was read: it holds no pages.
    has_rows = bool(counts)
    section_count = counts.pop(SEARCH_ONLY_PAGE_TYPE, 0)
    git_history_is_stale = _refresh_git_history_coverage(
        scope,
        _query_git_history_file_count(repo_path)
        if has_db and scope["git_history_coverage"]
        else None,
    )
    incomplete = _incomplete_index(repo_path, state)
    # A live update past the suspect age, worded as doctor and update word it.
    stuck_update = stuck_update_line(repo_path)
    pending_lanes = pending_decision_lanes(state, repo_path)
    # An unfinished init has no stamps yet; the resume line covers it.
    rescore = _rescore_pending(state) if incomplete is None else []
    from repowise.cli.commands._page_freshness import stale_page_count
    from repowise.core.pipeline.incremental.repair import owed_repair_line

    unfinished_update = owed_repair_line(state, repo_path)
    stale_pages = run_async(stale_page_count(repo_path))
    from repowise.cli.providers.vector_store import legacy_store_notice
    from repowise.core.persistence.vector_store.numpy_store import vectors_dir

    # An index whose only vectors are in a LanceDB store from before 0.63.
    legacy_vectors = legacy_store_notice(vectors_dir(repo_path))

    if fmt == "json":
        mapping = _mapping_report(repo_path)
        emit_json(
            {
                "repo": str(repo_path),
                # The preflight #1748 asks for: a machine consumer can read this
                # before paying for a coverage job, which today it cannot,
                # because every other field here reads healthy in the broken
                # state.
                "mapping_valid": mapping["mapping_valid"],
                "mapping": mapping,
                "indexed": True,
                "incomplete": incomplete,
                "stuck_update_lock": stuck_update,
                "unfinished_update": unfinished_update,
                "state": {
                    "last_sync_commit": state.get("last_sync_commit"),
                    "total_pages": state.get("total_pages", 0),
                    "provider": state.get("provider"),
                    "model": state.get("model"),
                    # The live rows, as the table shows: only init stamps state's.
                    "total_tokens": total_db_tokens if has_rows else state.get("total_tokens", 0),
                    "storage_bytes": storage_bytes,
                },
                "database_found": has_db,
                "pages_by_type": counts,
                "page_total": sum(counts.values()),
                "document_sections": section_count,
                "page_tokens": total_db_tokens,
                "stale_pages": stale_pages,
                "legacy_vector_store": legacy_vectors,
                "health": _query_health(repo_path),
                "next_actions": _next_actions_summary(_load_actions(repo_path) if has_db else None),
                # Coverage and runtime evidence: present, commit, age, fresh or stale.
                # ``None`` without a store, as the reader opens none.
                "evidence_freshness": _evidence_freshness(repo_path),
                "index_scope": scope,
                "upgrade_command": upgrade_command(scope),
                "model_command": model_command(scope),
                # The line MCP responses carry: the signed-in CLI on a paid
                # plan when there is one, else a key or a local model.
                "upgrade_line": _answers_line(repo_path, scope),
                "decision_lanes_pending": list(pending_lanes),
                "rescore_pending": rescore,
                "suggestions": [s.to_dict() for s in suggested_for(repo_path)],
            }
        )
        return

    mapping = _mapping_report(repo_path)
    if mapping["mapping_valid"] is False:
        # Printed before the state table: in the broken state every field in that
        # table reads correct, so a reader who sees it first has already been
        # told the index is fine.
        notices.print(
            f"[red]Path mapping broken:[/red] {mapping['reason']}. "
            "Run [bold]repowise init[/bold] to rebuild the repository identity."
        )
    if legacy_vectors is not None:
        notices.print(f"[yellow]{legacy_vectors}[/yellow]")

    # Totals from the live rows when the query worked. state.json counts
    # tombstoned pages too, and its token total is stamped only by init, so
    # beside the per-type table below it disagreed with it.
    total_pages = sum(counts.values()) if has_rows else state.get("total_pages", 0)
    total_tokens = total_db_tokens if has_rows else state.get("total_tokens", 0)
    state_table = Table(title="Sync State")
    state_table.add_column("Key", style="cyan")
    state_table.add_column("Value")
    state_table.add_row("Last sync commit", state.get("last_sync_commit", "—") or "—")
    if stuck_update is not None:
        state_table.add_row("Update lock", f"[yellow]{stuck_update}[/yellow]")
    if unfinished_update is not None:
        state_table.add_row("Unfinished update", f"[yellow]{escape(unfinished_update)}[/yellow]")
    state_table.add_row("Total pages", str(total_pages))
    state_table.add_row("Stale pages", str(stale_pages) if stale_pages is not None else "Unknown")
    state_table.add_row("Provider", state.get("provider", "—") or "—")
    state_table.add_row("Model", state.get("model", "—") or "—")
    state_table.add_row("Total tokens", f"{total_tokens:,}")
    state_table.add_row("Index storage", format_bytes(storage_bytes))
    state_table.add_row("Scope", scope_line(scope))
    coverage = scope["git_history_coverage"]
    if coverage:
        measured = coverage.get(
            "files_with_history", coverage.get("files_measured", coverage.get("files_indexed", "?"))
        )
        eligible = coverage.get("files_eligible", coverage.get("eligible_files", "?"))
        cap = commit_cap_label(scope["git_commit_cap"])
        coverage_value = f"{measured}/{eligible} files" + (f" ({cap})" if cap else "")
        if git_history_is_stale is None:
            coverage_value += " [dim](live coverage unavailable; showing stored value)[/dim]"
        elif git_history_is_stale:
            coverage_value += (
                " [dim](stored coverage is stale; run [bold]repowise update "
                "--index-only[/bold])[/dim]"
            )
        state_table.add_row(
            "Git coverage", coverage_value
        )
    fp = scope["file_pages"]
    if fp["eligible"] is not None:
        configured = "unlimited" if fp["configured_cap"] == 0 else fp["configured_cap"]
        if configured is None:
            configured = "auto"
        effective = "unlimited" if fp["effective_cap"] is None else fp["effective_cap"]
        state_table.add_row(
            "File pages",
            f"{fp['generated']}/{fp['eligible']} generated · {fp['omitted']} omitted · "
            f"cap {effective} (configured {configured})",
        )
    if scope["analysis"]["unavailable"]:
        state_table.add_row(
            "Unavailable analysis",
            ", ".join(scope["analysis"]["unavailable"]),
        )
    if scope["analysis"]["skipped"]:
        state_table.add_row("Intentionally skipped", ", ".join(scope["analysis"]["skipped"]))
    if scope["test_run"]:
        state_table.add_row("Test run", "documentation covers the top 10 files only")
    if _shows_upgrade_row(scope):
        state_table.add_row("Full upgrade", scope["upgrade"]["status"])
    if pending_lanes:
        state_table.add_row(
            "Decisions",
            f"{lanes_label(pending_lanes)} not read yet (needs a model): {model_command(scope)}",
        )
    console.print(state_table)

    # A template-only scope is a finished keyless index, not a broken one —
    # name the upgrade commands here too, since "Full upgrade  pending" above
    # names no command on its own (#3105). Mirrors the init closing note.
    if scope["content_provenance"] == "template":
        parts = [_answers_line(repo_path, scope)]
        if scope["search"]["semantic"] != "available":
            reindex = scope["search"]["next_command"] or "repowise reindex"
            parts.append(f"{reindex} adds semantic search.")
        console.print(f"[dim]{' '.join(p for p in parts if p)}[/dim]")
    elif upgrade_command(scope):
        console.print(
            f"[dim]Index only: no documentation yet. {upgrade_command(scope)} builds it from "
            "code and fills in the full git history (no key needed).[/dim]"
        )

    if stale_pages:
        from repowise.cli.commands._page_freshness import WHOLE_WIKI_REMEDY, stale_remedy
        from repowise.cli.commands.update_cmd.catch_up import catch_up_command

        remedy = (
            WHOLE_WIKI_REMEDY if stale_remedy(state, repo_path) == "model" else "refreshes them"
        )
        console.print(
            f"[dim]{stale_pages} stale page(s): {catch_up_command(repo_path)} {remedy}.[/dim]"
        )

    if not has_db:
        console.print(f"[yellow]Database not found at {db_path}.[/yellow]")
        return

    if page_query_error is not None:
        raise page_query_error
    if counts:
        pages_table = Table(title="Pages by Type")
        pages_table.add_column("Page Type", style="cyan")
        pages_table.add_column("Count", justify="right")
        for ptype, count in sorted(counts.items()):
            pages_table.add_row(ptype, str(count))
        pages_table.add_section()
        pages_table.add_row("[bold]Total[/bold]", f"[bold]{sum(counts.values())}[/bold]")
        pages_table.add_row("Total tokens", f"{total_db_tokens:,}")
        console.print(pages_table)
    if section_count:
        console.print(
            f"[dim]{section_count:,} document sections are kept for search and are not pages.[/dim]"
        )

    latency_table = _latency_table(repo_path)
    if latency_table is not None:
        console.print(latency_table)

    health_line = _query_health_line(repo_path)
    if health_line:
        console.print()
        console.print(health_line)
    if rescore:
        if not health_line:
            console.print()
        console.print(f"[dim]{_RESCORE_LINES[tuple(rescore)]}[/dim]")

    next_lines = _closing_lines(repo_path, incomplete, path)
    if next_lines:
        console.print()
        for line in next_lines:
            console.print(line)


def _closing_lines(repo_path: Path, incomplete: dict | None, path: str | None) -> list[str]:
    """What to do next: resume an unfinished index, or the next actions; then settings."""
    from repowise.core.setup_state import suggestions_unlocked

    view = None
    if incomplete is not None:
        lines = [_incomplete_line(incomplete)]
    else:
        view = _load_actions(repo_path)
        lines = _next_actions_lines(view)
        ladder = (_agent_line(repo_path, view), _running_line(view), _setup_tail(repo_path, view))
        lines += [t for t in ladder if t]
    if suggestions_unlocked(repo_path, view):
        settings_line = suggested_line(len(suggested_for(repo_path)), path)
        if settings_line:
            lines.append(f"[dim]{settings_line}[/dim]")
    return lines


def _agent_line(repo_path: Path, view: dict | None) -> str | None:
    """The agent rung: its calls once one has called, else connect one or restart it and ask."""
    if view is None:
        return None
    from repowise.core.analysis.actions.setup import view_onboarding

    setup = view.get("setup") or {}
    calls = setup.get("agent_calls")
    if calls:
        first = setup.get("first_call_at")
        when = f", the first on {first[:10]}" if isinstance(first, str) else ""
        return f"[dim]Agent: {calls:,} calls{when}[/dim]"
    step = view_onboarding(view, repo_path)
    if step is None or step["stage"] != "connect_agent":
        return None
    command = f" [bold]{escape(step['command'])}[/bold]" if step["command"] else ""
    return f"{escape(step['impact'])}{command}"


def _running_line(view: dict | None) -> str | None:
    """The running-system rung: connected, or its first step as ``repowise next`` lists it."""
    from repowise.core.analysis.actions.model import RUNGS

    rung = RUNGS["running_system"]
    setup = (view or {}).get("setup") or {}
    if rung in (setup.get("rungs_done") or ()):
        return "[dim]Running system: connected[/dim]"
    step = next(
        (a for h in (view or {}).get("horizons", {}).values() for a in h["actions"] if a.get("rung") == rung),
        None,
    )
    if step is None:
        return None
    command = f" ([bold]{escape(step['command'])}[/bold])" if step.get("command") else ""
    return f"Running system: {escape(step['title'])}{command}"
