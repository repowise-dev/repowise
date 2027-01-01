"""Index reads behind components: the file list, derivation inputs, rollup rows."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

from repowise.core.analysis.dead_code.serving import fold_dead_files, split_listed
from repowise.core.components.catalog import Catalog, Component, read_catalog
from repowise.core.components.ownership import Activity, assess_component, build_activity
from repowise.core.components.resolve import (
    REPO_ROOT,
    ResolvedComponents,
    derive_from_build_units,
    derive_from_directories,
    derive_from_modules,
    repo_wide_when_flat,
    resolve_components,
)
from repowise.core.components.rollup import rollup_component
from repowise.core.persistence.crud import code_file_rows, indexed_file
from repowise.core.persistence.crud.analysis.dead_code import stored_production_findings
from repowise.core.persistence.crud.repository import ANALYSIS_RAN_KEY, failed_stage
from repowise.core.persistence.models import (
    DeadCodeFinding,
    GitCommit,
    GitCommitFile,
    GitMetadata,
    GraphNode,
    HealthFileMetric,
    Page,
    Repository,
)


@dataclass
class RepoComponents:
    catalog: Catalog
    resolved: ResolvedComponents
    test_files: set[str] = field(default_factory=set)
    #: A name that has moved, lower case, to the component it stood for before.
    meant: dict[str, str] = field(default_factory=dict)


async def load_repo_components(
    session: Any,
    repository_id: str,
    repo_root: Path | str,
    *,
    is_excluded: Callable[[str], bool] | None = None,
) -> RepoComponents:
    """Declared and derived components for one indexed repository."""
    from repowise.core.workspace.config import member_alias

    root = Path(repo_root).resolve()
    catalog = read_catalog(repo_root)
    rows = (
        await session.execute(
            select(GraphNode.node_id, GraphNode.is_test).where(
                GraphNode.repository_id == repository_id, indexed_file()
            )
        )
    ).all()
    rows = [r for r in rows if not (is_excluded and is_excluded(r[0]))]
    files = [r[0] for r in rows]

    repo_name = member_alias(root) or root.name
    derived = await _build_unit_components(session, repository_id, files, repo_name, root.name)
    if not derived:
        modules = (
            await session.execute(
                select(Page.target_path, Page.title).where(
                    Page.repository_id == repository_id,
                    Page.page_type == "module_page",
                    Page.freshness_status != "tombstone",
                )
            )
        ).all()
        derived = derive_from_modules((m[0], m[1]) for m in modules) or derive_from_directories(
            files
        )
        derived = repo_wide_when_flat(derived, files, repo_name, root.name)
    meant = await _earlier_meanings(session, repository_id, root, catalog.components, derived)
    return RepoComponents(
        catalog=catalog,
        resolved=resolve_components(catalog.components, derived, files, meant),
        test_files={r[0] for r in rows if r[1]},
        meant=meant,
    )


#: Snapshot rows read for the earlier meaning of a moved name, newest first.
#: Ceiling: a name that moved longer ago reads as one nothing is known of.
_MEANING_ROWS = 500


async def _earlier_meanings(
    session: Any,
    repository_id: str,
    root: Path,
    declared: list[Component],
    derived: list[Component],
) -> dict[str, str]:
    """The names that belong to another component now, to the one the newest snapshot
    that says otherwise gave them to, or else the workspace's stored graph."""
    from repowise.core.events.snapshot import component_definition, read_facts
    from repowise.core.persistence.models import ComponentSnapshot, SnapshotRun

    now = {c.name.lower(): c for c in derived}
    moved = {
        name
        for c in derived
        for name in map(str.lower, c.former)
        # The repo-wide component has always had the repo's name.
        if (holder := now.get(name, c)) is not c and holder.root != REPO_ROOT
    }
    if not moved:
        return {}
    sources = {c.source for c in declared}
    by_definition: dict[str, str] = {}
    for comp in derived:
        # In 0.65 a workspace gave each service's folder as the component's glob.
        shapes = [([], source) for source in {comp.source, *sources}]
        for paths, source in [*shapes, ([f"{comp.root}/**"], "service")]:
            by_definition[component_definition(paths, comp.root, source)] = comp.name
    rows = await session.execute(
        select(ComponentSnapshot.component, ComponentSnapshot.facts_json)
        .join(SnapshotRun, SnapshotRun.id == ComponentSnapshot.run_id)
        .where(
            SnapshotRun.repository_id == repository_id,
            func.lower(ComponentSnapshot.component).in_(sorted(moved)),
            # What the name means now is in every newer run, and would fill the limit.
            *(
                ~(
                    (func.lower(ComponentSnapshot.component) == name.lower())
                    & ComponentSnapshot.facts_json.contains(definition)
                )
                for definition, name in by_definition.items()
                if name.lower() in moved
            ),
        )
        .order_by(SnapshotRun.taken_at.desc())
        .limit(_MEANING_ROWS)
    )
    out: dict[str, str] = {}
    for name, raw in rows:
        facts = read_facts(name, raw) or {}
        had = by_definition.get(str(facts.get("definition")))
        if had and had.lower() != name.lower():
            out.setdefault(name.lower(), had)
    by_root = {c.root: c.name for c in derived}
    for name, path in _earlier_service_names(root).items():
        had = by_root.get(path)
        if name in moved and had and had.lower() != name:
            out.setdefault(name, had)
    return out


def _earlier_service_names(root: Path) -> dict[str, str]:
    """What the services here were called, by the workspace graph; empty outside a workspace."""
    from repowise.core.workspace.config import find_workspace_root, member_alias
    from repowise.core.workspace.system_graph import earlier_service_names, load_system_graph

    alias, ws_root = member_alias(root), find_workspace_root(root)
    graph = load_system_graph(ws_root) if alias and ws_root else None
    return earlier_service_names(graph, alias) if graph and alias else {}


async def _build_unit_components(
    session: Any, repository_id: str, files: list[str], repo_name: str, checkout: str
) -> list[Component]:
    """Components for the repo's stored build units (:func:`derive_from_build_units`),
    each called what the service there is called."""
    from repowise.core.build_units.services import services_of_units
    from repowise.core.persistence.crud.build_units import load_build_unit_rows

    units = await load_build_unit_rows(session, repository_id)
    services = await services_of_units(session, repository_id, units)
    names = {path: services.name_of(path, repo_name) for path in services.paths}
    return derive_from_build_units([(u.name, u.root) for u in units], files, repo_name, names, checkout)


_GIT_COLUMNS = (
    GitMetadata.file_path,
    GitMetadata.is_hotspot,
    GitMetadata.temporal_hotspot_score,
    GitMetadata.bus_factor,
    GitMetadata.primary_owner_name,
    GitMetadata.primary_owner_email,
    GitMetadata.top_authors_json,
)


#: Bound parameters per ``IN`` list, well under SQLite's variable limit.
_CHUNK = 500


async def _rows_for(session: Any, query: Any, path_col: Any, files: list[str]) -> list[Any]:
    """*query* narrowed to *files* in SQL, one chunked ``IN`` at a time."""
    out: list[Any] = []
    for i in range(0, len(files), _CHUNK):
        out.extend((await session.execute(query.where(path_col.in_(files[i : i + _CHUNK])))).all())
    return out


def _stamped(settings_json: str | None, stage: str) -> bool:
    """Whether *settings_json* carries the success stamp of *stage*."""
    try:
        stamps = json.loads(settings_json or "{}").get(ANALYSIS_RAN_KEY)
    except (TypeError, ValueError, AttributeError):
        return False  # an unreadable settings blob proves nothing either way
    return isinstance(stamps, dict) and bool(stamps.get(stage))


async def dead_code_ran(session: Any, repository_id: str) -> bool:
    """Whether dead-code analysis ever persisted a result for the repository.

    The stage stamp proves a run that found nothing; finding rows cover indexes
    written before stamps existed (the rule ``analysis_ran_at`` serves by).
    """
    raw = await session.scalar(
        select(Repository.settings_json).where(Repository.id == repository_id)
    )
    if _stamped(raw, "dead_code"):
        return True
    found = await session.scalar(
        select(DeadCodeFinding.id).where(DeadCodeFinding.repository_id == repository_id).limit(1)
    )
    return found is not None


async def dead_code_failed(session: Any, repository_id: str) -> bool:
    """Whether the last run that tried the dead-code pass raised.

    Its stored findings are then missing or the previous run's. An index that
    never stamped (written before stamps existed) reads as not failed.
    """
    raw = await session.scalar(
        select(Repository.settings_json).where(Repository.id == repository_id)
    )
    return _stamped(raw, failed_stage("dead_code"))


async def component_rollups(
    session: Any,
    repository_id: str,
    files_by_component: dict[str, list[str]],
    test_files: set[str],
    *,
    cut: Mapping[str, Any] | None = None,
    every_stored: bool = False,
) -> dict[str, dict[str, Any]]:
    """Rollup figures per component name, from one read of each fact table.

    The union of every component's files is read once per table (chunked
    ``IN``), and the dead-code run status once, whatever the batch size; the
    rows are then partitioned by file, so each component folds only its own.
    *cut* is ``lookup`` and ``alias`` for the dead-code cross-repo cut.
    *every_stored* counts the dead-code findings that need a look too, for a
    comparison over time: a finding that ages onto the default list is not new.
    """
    files = sorted({f for paths in files_by_component.values() for f in paths})
    git = await _rows_for(
        session,
        select(*_GIT_COLUMNS).where(code_file_rows(repository_id)),
        GitMetadata.file_path,
        files,
    )
    health = await _rows_for(
        session,
        select(HealthFileMetric).where(HealthFileMetric.repository_id == repository_id),
        HealthFileMetric.file_path,
        files,
    )
    # The findings the Dead code page counts: open, in production code.
    findings, _outside = (
        await stored_production_findings(session, repository_id, **(cut or {}))
        if files
        else ([], {})
    )
    in_batch = set(files)
    findings = [f for f in findings if f.file_path in in_batch]
    listed, rest = (fold_dead_files(findings), []) if every_stored else split_listed(findings)
    rest_by_file = Counter(f.file_path for f in rest)
    ran = await dead_code_ran(session, repository_id) if files else False
    git_rows = {r.file_path: dict(r._mapping) for r in git}
    health_rows = {r[0].file_path: r[0] for r in health}
    dead_by_file: dict[str, list[tuple[str, int | None]]] = {}
    for f in listed:
        dead_by_file.setdefault(f.file_path, []).append((f.file_path, f.lines))
    return {
        name: rollup_component(
            paths,
            test_files=test_files,
            git_rows=git_rows,
            health_rows=health_rows,
            dead_rows=[row for p in paths for row in dead_by_file.get(p, ())],
            dead_need_a_look=[p for p in paths for _ in range(rest_by_file[p])],
            dead_code_ran=ran,
        )
        for name, paths in files_by_component.items()
    }


async def load_activity(session: Any, repository_id: str, files: list[str]) -> Activity:
    """Recent commit activity on *files*, and every author the index knows."""
    from datetime import timedelta

    from repowise.core.analysis.owners import ACTIVITY_WINDOW_DAYS
    from repowise.core.utc import as_utc

    authors = (
        await session.execute(
            select(GitCommit.author_name, GitCommit.author_email, func.count()).where(
                GitCommit.repository_id == repository_id
            ).group_by(GitCommit.author_name, GitCommit.author_email)
        )
    ).all()
    # The bound keeps the stored value's form (naive on SQLite), as other window reads do.
    newest = await session.scalar(
        select(func.max(GitCommit.committed_at)).where(GitCommit.repository_id == repository_id)
    )
    recent: list[Any] = []
    if newest is not None and files:
        query = (
            select(
                GitCommitFile.file_path,
                GitCommit.sha,
                GitCommit.author_name,
                GitCommit.author_email,
            )
            .join(
                GitCommit,
                (GitCommit.repository_id == GitCommitFile.repository_id)
                & (GitCommit.sha == GitCommitFile.sha),
            )
            .where(
                GitCommitFile.repository_id == repository_id,
                GitCommit.committed_at >= newest - timedelta(days=ACTIVITY_WINDOW_DAYS),
            )
        )
        recent = await _rows_for(session, query, GitCommitFile.file_path, files)
    # One pair per commit, so the resolver's counts match every other people figure.
    pairs = [(name, email) for name, email, n in authors for _ in range(n)]
    return build_activity(pairs, [tuple(r) for r in recent], as_utc(newest))


async def component_ownership(
    session: Any,
    repository_id: str,
    repo_root: Path | str,
    components: list[tuple[Component, list[str]]],
    bus_factors: dict[str, dict[str, Any]] | None = None,
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """The ``ownership`` block per component name (see :mod:`.ownership`), and
    the team directory's read problems."""
    from repowise.core.ownership.directory import team_directories

    declared = team_directories.get().load(Path(repo_root))
    files = sorted({f for _c, paths in components for f in paths})
    activity = await load_activity(session, repository_id, files)
    out = {
        comp.name: assess_component(
            comp, paths, declared, activity, (bus_factors or {}).get(comp.name)
        )
        for comp, paths in components
    }
    return out, list(declared.issues)
