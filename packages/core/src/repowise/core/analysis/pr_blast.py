"""PR blast radius analyzer.

Given a set of changed files, computes:
  - Direct risk per file (hotspot * centrality)
  - Transitive affected files (graph ancestors up to max_depth)
  - Co-change warnings (historical co-change partners NOT in the PR)
  - Recommended reviewers (top owners of affected files)
  - Test gaps (affected files without a corresponding test file)
  - Structural impact heuristic (0-10; uncalibrated, not a probability)

Reuses existing data: graph_nodes/graph_edges (SQL), git_metadata, and the
co_change_partners_json field stored in git_metadata rows.
"""

from __future__ import annotations

import asyncio
import math
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.analysis.risk_semantics import structural_impact_contract
from repowise.core.author_identity import same_person_on_screen
from repowise.core.co_change import parse_partners
from repowise.core.exclusion import build_exclude_spec, is_excluded
from repowise.core.ingestion.models import FILE_DEPENDENCY_EDGE_TYPES
from repowise.core.persistence.index_cache import IndexStampCache
from repowise.core.persistence.models import GitMetadata, GraphNode, HealthFileMetric, Repository


def rank_tests_by_reach(by_file: Mapping[str, Iterable[str]]) -> list[str]:
    """Test ids ordered by how many changed files each one reaches.

    Callers cap this list and tell the agent to run the head of it first, so a
    flat alphabetical sort hands over the head of the alphabet rather than the
    tests that cover most of the change. Ties keep alphabetical order, which
    leaves a single-file change ordered exactly as before.
    """
    reach = Counter(test_id for tests in by_file.values() for test_id in tests)
    return sorted(reach, key=lambda t: (-reach[t], t))


async def untested_files(session: AsyncSession, repo_id: str, paths: list[str]) -> list[str]:
    """The code files among *paths* nothing can be shown to test, in their order.

    The ``untested`` rows of :func:`file_tests`.
    """
    rows = await file_tests(session, repo_id, paths)
    return [p for p, row in rows.items() if row.state == "untested"]


@dataclass(frozen=True)
class FileTests:
    """What shows that tests exercise one file (:func:`file_tests`).

    ``state``: ``test`` (a test file itself), ``not_code`` (a manifest, a
    workflow), ``type_only`` (declares only types or nothing of its own),
    ``new`` (a file the index has not seen, which no index can vouch for
    either way), ``not_applicable`` (generated, vendored, build, tooling or
    docs example code, or a migration: no test is owed,
    :func:`~repowise.core.code_origin.owes_a_test`), ``tested``, ``cannot_tell``
    (only a chain of imports leads from a test to it) or ``untested``.
    The three test tuples are the evidence, strongest first; any one makes
    the file ``tested``.
    """

    state: Literal[
        "test",
        "not_code",
        "type_only",
        "new",
        "not_applicable",
        "tested",
        "cannot_tell",
        "untested",
    ]
    #: Tests with a per-test coverage row for the file (execution proof).
    covered_by: tuple[str, ...] = ()
    #: Test files that reach it in the dependency graph (a recorded edge).
    reached_by: tuple[str, ...] = ()
    #: Test files named for it by convention (its direct test file).
    named_by: tuple[str, ...] = ()


async def file_tests(session: AsyncSession, repo_id: str, paths: list[str]) -> dict[str, FileTests]:
    """A :class:`FileTests` row per path in *paths*, in their order.

    Three signals, in descending order of what they can prove, and a file
    only becomes ``untested`` when all three stay silent. Asserting "nothing
    tests this" is the one claim here that costs a reader something if it is
    wrong, so the bar for making it is no evidence at all.

    1. A per-test coverage row (from ``repowise coverage add``) is
       execution-*proof*.
    2. A test file reaching it in the dependency graph is evidence, not proof,
       but a recorded edge, not a guess, and it finds the suites that
       name their tests for behaviour instead of for the file under test.
       That covers a test loading it through its own package (an
       ``__init__`` re-export, a registry beside it), never one reaching it
       only through a hub (:func:`~repowise.core.analysis.test_reach.walk.package_walk`).
    3. A test named for it by convention (``tests_matching_by_name``, also
       tried with a dispatch-role prefix stripped), an honest "unknown",
       never asserted as untested.

    Test files, files that are not code (a manifest, a workflow), and files
    that declare only types or nothing of their own
    (:func:`~repowise.core.analysis.test_reach.is_type_only`, read from the
    repository's checkout) are never ``untested``: they need no test of
    their own. Nor is a file the index has not seen (one the change adds):
    it is ``new``, since its tests and callers are not in the graph yet.
    """
    from repowise.core.analysis.test_reach.db import stored_origins
    from repowise.core.analysis.test_reachability import cached_test_files

    if not paths:
        return {}
    test_files = await cached_test_files(session, repo_id)
    indexed_files = await _indexed_files(session, repo_id)
    rows, candidates = settle_file_tests(
        paths,
        test_files=test_files,
        indexed_files=indexed_files,
        origins=await stored_origins(session, repo_id, paths),
    )
    if candidates:
        rows.update(
            await _code_file_tests(session, repo_id, candidates, test_files, indexed_files or ())
        )
    return {p: rows[p] for p in dict.fromkeys(paths)}


def settle_file_tests(
    paths: Iterable[str],
    *,
    test_files: frozenset[str],
    indexed_files: frozenset[str] | None,
    origins: Mapping[str, str | None],
) -> tuple[dict[str, FileTests], list[str]]:
    """``(rows, candidates)``: the :func:`file_tests` rows a path's kind settles
    before any evidence is read (``test``, ``not_code``, ``new``,
    ``not_applicable``), and the code files left for :func:`judge_file_tests`,
    in order.

    *test_files* are the indexed test files, *indexed_files* every indexed file
    (``None``: no index to call a file ``new`` by), *origins* the stored
    ``code_origin`` by path (a path without one reads its path's).
    """
    from repowise.core.code_origin import owes_a_test

    rows: dict[str, FileTests] = {}
    candidates: list[str] = []
    for p in dict.fromkeys(paths):
        known = _known_state(p, test_files, indexed_files)
        if known is not None:
            rows[p] = FileTests(known)
        elif not owes_a_test(p, origins.get(p)):
            rows[p] = FileTests("not_applicable")
        else:
            candidates.append(p)
    return rows, candidates


def judge_file_tests(
    candidates: Iterable[str],
    *,
    covered: Mapping[str, Iterable[str]],
    reached: Mapping[str, Iterable[str]],
    test_files: frozenset[str],
    indexed_files: frozenset[str] | tuple[()],
    unknown: Collection[str] = (),
) -> dict[str, FileTests]:
    """``tested``, ``cannot_tell`` or ``untested`` for each of *candidates* (code files
    :func:`settle_file_tests` left), from its evidence, strongest first.

    *covered* is each file's tests with a per-test coverage row, *reached* the
    test files reaching it in the dependency graph (``tests_reaching_by_tier``
    with ``helpers=True``); a name match against *test_files* is the third
    signal. A file with none is ``untested``, or ``cannot_tell`` when it is among
    *unknown* (the graph cannot answer for it either way). Whether an untested file declares
    only types (``type_only``) needs its source, so it is the caller's.
    """
    from repowise.core.analysis.test_reachability import tests_named_for

    candidates = list(candidates)
    named = tests_named_for(candidates, test_files, indexed_files)
    rows: dict[str, FileTests] = {}
    for p in candidates:
        # The graph's rule has already weighed the names of a file it cannot answer for.
        by_name = tuple(named[p].tests) if p in named and p not in unknown else ()
        evidence = (tuple(covered.get(p, ())), tuple(reached.get(p, ())), by_name)
        silent = "cannot_tell" if p in unknown else "untested"
        rows[p] = FileTests("tested" if any(evidence) else silent, *evidence)
    return rows


async def _indexed_files(session: AsyncSession, repo_id: str) -> frozenset[str] | None:
    """Every indexed file path; ``None`` when there is no index to judge "new" by."""
    from repowise.core.analysis.test_reachability import cached_file_paths

    # No file nodes at all is no index, not a repository of new files.
    try:
        return await cached_file_paths(session, repo_id) or None
    except Exception:
        return None


def _known_state(
    path: str, test_files: frozenset[str], indexed_files: frozenset[str] | None
) -> Literal["test", "not_code", "new"] | None:
    """The state a path has by what it is, before any walk; ``None`` for indexed code."""
    from repowise.core.analysis.test_selection import is_code_file
    from repowise.core.test_paths import in_test_tree

    # A test the index has not seen yet (one the change adds) is still a test.
    if path in test_files or in_test_tree(path):
        return "test"
    if not is_code_file(path):
        return "not_code"
    if indexed_files is not None and path not in indexed_files:
        return "new"
    return None


async def _code_file_tests(
    session: AsyncSession,
    repo_id: str,
    candidates: list[str],
    test_files: frozenset[str],
    indexed_files: frozenset[str] | tuple[()],
) -> dict[str, FileTests]:
    """:func:`file_tests` for code files that are not tests themselves."""
    from repowise.core.analysis.test_reachability import (
        any_tests_reaching,
        read_under,
        type_only_files,
    )
    from repowise.core.persistence.crud import covered_source_files

    covered = await covered_source_files(session, repo_id, set(candidates))
    # The answer the Tests page gives. Degrades to "cannot tell" and never
    # raises: a failed walk must not turn into a false accusation.
    walked = True
    try:
        found = await any_tests_reaching(session, repo_id, candidates)
    except Exception:
        found, walked = {}, False
    unknown = {p for p, row in found.items() if row.state == "cannot_tell"}
    reached = {
        p: row.reached.tests if row.reached else row.mocked_by
        for p, row in found.items()
        if p not in unknown and not (row.reached and row.reached.via == "name-match")
    }
    rows = judge_file_tests(
        candidates,
        covered=covered,
        reached=reached,
        test_files=test_files,
        indexed_files=indexed_files,
        unknown=unknown,
    )
    if not walked:
        silent = FileTests("cannot_tell")
        rows = {p: silent if row.state == "untested" else row for p, row in rows.items()}
    gaps = [p for p, row in rows.items() if row.state in ("untested", "cannot_tell")]
    if gaps:
        root = (
            await session.execute(select(Repository.local_path).where(Repository.id == repo_id))
        ).scalar_one_or_none()
        for p in type_only_files(gaps, read_under(root)):
            rows[p] = FileTests("type_only")
    return rows


#: Package manifests per index state: scanning a checkout's package roots
#: takes most of a second on a large repository, and they move only with it.
_MANIFESTS = IndexStampCache(8)


async def _test_runs(session: AsyncSession, repo_id: str, tests: list[str]) -> dict[str, list[str | None]]:
    """Where each test runs (``npm --prefix pkg test``, a Go package...), from the
    checkout's package roots. Without a checkout, only root-level JS runs are known."""
    from repowise.core.ingestion.package_roots import scan_package_manifests
    from repowise.core.test_runners.packages import js_root_runs, runs_for_tests

    root = (
        await session.execute(select(Repository.local_path).where(Repository.id == repo_id))
    ).scalar_one_or_none()
    if not root or not Path(root).is_dir():
        return js_root_runs(tests)
    key = await _MANIFESTS.key(session, repo_id, root)
    if key not in _MANIFESTS:
        _MANIFESTS.remember(key, await asyncio.to_thread(scan_package_manifests, root))
    return await asyncio.to_thread(runs_for_tests, Path(root), _MANIFESTS.get(key), tests)


async def run_commands(
    session: AsyncSession, repo_id: str, tests: list[str], total: int | None = None
) -> list[str]:
    """The commands that run *tests*, one per runner; *total* counts a capped list's whole."""
    from repowise.core.analysis.health.refactoring.commands import commands_for_tests

    if not tests:
        return []
    runs = await _test_runs(session, repo_id, tests)
    return commands_for_tests(tests, total=total, runs=runs)


def _by_person(emails: list[str], names: Mapping[str, str]) -> list[list[str]]:
    """*emails* grouped by the person a reader sees, each group in the given order."""
    groups = same_person_on_screen((names.get(e), e) for e in emails)
    return [[emails[i] for i in group] for group in groups]


def _addresses(emails: list[str]) -> dict[str, Any]:
    """One person's address fields: the first as ``email``, the rest when there are any."""
    first, *others = emails
    return {"email": first, **({"other_emails": others} if others else {})}


class PRBlastRadiusAnalyzer:
    """Compute blast radius for a proposed PR given its changed files."""

    def __init__(
        self,
        session: AsyncSession,
        repo_id: str,
        repository_alias: str | None = None,
    ) -> None:
        self._session = session
        self._repo_id = repo_id
        self._repository_alias = repository_alias

    async def analyze_files(
        self,
        changed_files: list[str],
        max_depth: int = 3,
        exclude_spec: Any = None,
        *,
        with_graph: bool = False,
        deleted: Collection[str] = (),
    ) -> dict:
        """Return full blast-radius analysis for the given changed files.

        Parameters
        ----------
        changed_files:
            Relative file paths that are modified in the PR.
        max_depth:
            Maximum BFS depth for transitive ancestor lookup.
        with_graph:
            Also name, for each transitive file, the file it was reached
            through (``via``), and add ``affected_signals``: per affected
            file, its hotspot verdict, health score and module. Off by
            default, so the MCP reply that reuses this analysis keeps its size.
            A screen's ``test_impact`` holds only tests that can still run.
        deleted:
            The paths the change removes: a test among them is not one to run.
        """
        if exclude_spec is None:
            repo_path = (
                await self._session.execute(
                    select(Repository.local_path).where(Repository.id == self._repo_id)
                )
            ).scalar_one_or_none()
            if repo_path:
                exclude_spec = build_exclude_spec(repo_path)
        changed_files = [
            path for path in changed_files if not (exclude_spec and is_excluded(path, exclude_spec))
        ]
        changed_set = set(changed_files)

        # 1. Per-file direct risk
        direct_risks = await self._score_files(changed_files)

        # 2. Transitive affected files
        transitive_affected = await self._transitive_affected(
            changed_files, max_depth, exclude_spec, with_via=with_graph
        )
        # Sorted, because this list is cut before it is shown. ``test_gaps``
        # preserves this order and ``get_risk``'s PR directive renders three of
        # it as ``missing_tests``, the third line an agent is told to read.
        # A bare set union is hash-ordered, so which three appeared varied
        # between processes on identical input. The scale is a PR's own changed
        # files, not the whole affected set — ``directives`` filters to those
        # before cutting — so this is a handful of paths, reported stably.
        all_affected_paths = sorted(changed_set | {e["path"] for e in transitive_affected})

        # 3. Co-change warnings
        cochange_warnings = await self._cochange_warnings(changed_files, changed_set)

        # 4. Recommended reviewers (over all affected files)
        recommended_reviewers = await self._recommend_reviewers(all_affected_paths, with_names=with_graph)

        # 5. Test gaps
        test_gaps = await self._find_test_gaps(all_affected_paths)

        # 6. Canonical test impact: the typed population MCP and REST consume.
        test_impact = await self._test_impact(changed_files, exclude_spec=exclude_spec)

        # 7. Structural impact heuristic (0-10). The compatibility field is an
        #    exact alias supplied by the shared public semantics contract.
        structural_impact_score = self._compute_overall_risk(direct_risks, transitive_affected)
        from repowise.core.code_origin import path_origin

        extras: dict[str, Any] = {}
        if with_graph:
            from repowise.core.analysis.test_impact import without_missing_tests

            test_impact = without_missing_tests(test_impact, deleted)
            extras = await self._screen_extras(all_affected_paths, changed_files, test_impact)
        is_test = {s["path"]: s["is_test"] for s in extras.get("affected_signals", [])}
        return {
            "direct_risks": direct_risks,
            "transitive_affected": transitive_affected,
            "cochange_warnings": cochange_warnings,
            "recommended_reviewers": recommended_reviewers,
            "test_gaps": test_gaps,
            "test_impact": test_impact,
            # Non-test dependents floor the band, as MCP's ``may_break`` total does.
            **structural_impact_contract(
                structural_impact_score,
                dependents=sum(
                    not is_test.get(e["path"], path_origin(e["path"]) == "test")
                    for e in transitive_affected
                ),
            ),
            **extras,
        }

    async def _screen_extras(
        self, affected: list[str], changed_files: list[str], test_impact: dict
    ) -> dict[str, Any]:
        """What a review screen adds: per-file signals, who owns the changed
        files, and the commands that run the recommended tests."""
        from repowise.core.analysis.test_reachability import cached_test_files

        test_files = await cached_test_files(self._session, self._repo_id)
        return {
            "affected_signals": await self._affected_signals(affected, test_files),
            "changed_owners": await self._changed_owners(changed_files),
            "test_commands": await self._test_commands(test_impact),
        }

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    async def _score_files(self, paths: list[str]) -> list[dict]:
        """Return direct risk records for each changed file."""
        if not paths:
            return []

        # Fetch git_metadata for all paths in one query
        res = await self._session.execute(
            select(GitMetadata).where(
                GitMetadata.repository_id == self._repo_id,
                GitMetadata.file_path.in_(paths),
            )
        )
        meta_by_path: dict[str, Any] = {m.file_path: m for m in res.scalars().all()}

        # Fetch graph node pagerank (used as centrality proxy)
        node_res = await self._session.execute(
            select(GraphNode).where(
                GraphNode.repository_id == self._repo_id,
                GraphNode.node_id.in_(paths),
            )
        )
        node_by_path: dict[str, Any] = {n.node_id: n for n in node_res.scalars().all()}

        results: list[dict[str, Any]] = []
        for path in paths:
            meta = meta_by_path.get(path)
            node = node_by_path.get(path)
            temporal = float(getattr(meta, "temporal_hotspot_score", 0.0) or 0.0)
            churn_pct = float(getattr(meta, "churn_percentile", 0.0) or 0.0)
            hotspot = bool(getattr(meta, "is_hotspot", False))
            centrality = float(getattr(node, "pagerank", 0.0) or 0.0)
            structural_score = self._score_file(temporal, centrality)
            results.append(
                {
                    "path": path,
                    "structural_score": round(structural_score, 4),
                    # Compatibility alias for pre-semantics clients.
                    "risk_score": round(structural_score, 4),
                    "temporal_hotspot": round(temporal, 4),
                    "churn_percentile": round(churn_pct, 4),
                    # Published so a consumer stops re-deriving it from the
                    # churn conjunct alone, which on a dormant repository is
                    # just its top quartile.
                    "is_hotspot": hotspot,
                    "centrality": round(centrality, 6),
                }
            )

        results.sort(key=lambda x: -float(x["structural_score"]))
        return results

    @staticmethod
    def _score_file(temporal_hotspot_score: float, centrality: float) -> float:
        """Compute file-level risk: centrality * (1 + temporal_hotspot_score).

        Both inputs are repo-coupled -- the multiplier grows with commit
        velocity, and pagerank sums to 1 so mean centrality is ``1/file_count``
        -- so the score compares files within one change set and nothing across
        repositories.

        Substituting ``churn_percentile`` here was measured on 397 merged PRs
        and rejected: it moved every moderate-band PR into localized, because a
        bounded [1, 2] multiplier collapses an exponential tuned against an
        unbounded one, and re-tuning that exponent would fit the constant to
        this repository's file count. The rank is published beside the raw
        value instead.
        """
        return centrality * (1.0 + temporal_hotspot_score)

    async def _transitive_affected(
        self,
        changed_files: list[str],
        max_depth: int,
        exclude_spec: Any = None,
        *,
        with_via: bool = False,
    ) -> list[dict]:
        """BFS over reverse graph edges (source_node_id -> target_node_id direction).

        We want files that *import* the changed files (i.e. are affected when a
        changed file changes).  In graph_edges, a dependency edge means
        ``source imports target``, so we look for rows where
        ``target_node_id IN (frontier)`` and collect the ``source_node_id``
        values — those are the files that depend on our changed set.

        Not every row is a dependency edge, though, which is what the sentence
        above used to assume. ``co_changes`` rows live in the same table, so an
        unfiltered BFS treated "these two files tend to change together" as
        "this file imports that one" and walked through it, then walked
        through *that* file's co-change partners at the next depth. On this
        repository a PR touching ``core/__init__.py`` reached five co-change
        rows and two real importers at depth 1, and since ``may_break`` is
        capped at five and sorted by depth, the noise crowded out the answer.
        Those partners are already reported, correctly labelled, by
        :meth:`_cochange_warnings`.
        """
        visited: dict[str, int] = {}  # path -> depth at which it was first reached
        # path -> the first (sorted) frontier file it imports, for a drawing.
        via: dict[str, str] = {}
        # Sorted, not just deduped. This walk's output is cut twice downstream
        # — ``may_break`` takes 15 of it, and that is the first field
        # ``get_risk``'s PR directive tells an agent to read — so the order
        # inside a depth band decides what an agent is shown. A hash-ordered
        # seed plus an unordered ``SELECT DISTINCT`` made that order vary
        # between processes on identical input.
        frontier = sorted(set(changed_files))

        for depth in range(1, max_depth + 1):
            if not frontier:
                break
            # SQLite / SQLAlchemy compatible IN query via text()
            placeholders = ",".join(f":p{i}" for i in range(len(frontier)))
            allowed = ",".join(f":e{i}" for i in range(len(FILE_DEPENDENCY_EDGE_TYPES)))
            params: dict[str, Any] = {"repo_id": self._repo_id}
            params.update({f"p{i}": v for i, v in enumerate(frontier)})
            params.update({f"e{i}": v for i, v in enumerate(sorted(FILE_DEPENDENCY_EDGE_TYPES))})
            rows = await self._session.execute(
                text(
                    f"SELECT DISTINCT e.source_node_id, e.target_node_id FROM graph_edges e "
                    f"JOIN graph_nodes source ON source.repository_id = e.repository_id "
                    f"AND source.node_id = e.source_node_id AND source.node_type = 'file' "
                    f"JOIN graph_nodes target ON target.repository_id = e.repository_id "
                    f"AND target.node_id = e.target_node_id AND target.node_type = 'file' "
                    f"WHERE e.repository_id = :repo_id "
                    f"AND e.target_node_id IN ({placeholders}) "
                    f"AND e.edge_type IN ({allowed})"
                ),
                params,
            )
            changed = set(changed_files)
            reached: dict[str, str] = {}
            for src, target in rows:
                if src in visited or src in changed or is_excluded(src, exclude_spec):
                    continue
                if src not in reached or target < reached[src]:
                    reached[src] = target
            for src in sorted(reached):
                visited[src] = depth
                via[src] = reached[src]
            frontier = sorted(reached)

        # Depth first, then path: a sort on depth alone is stable, so files
        # sharing a depth kept the row order the query happened to return.
        return [
            {
                "path": p,
                "depth": d,
                "distance": d,
                "direct": d == 1,
                "direction": "dependent_to_dependency",
                "evidence_kind": "structural",
                "claim": "structural_reach",
                "runtime_breakage_claim": False,
                **({"via": via[p]} if with_via else {}),
            }
            for p, d in sorted(visited.items(), key=lambda item: (item[1], item[0]))
        ]

    async def _affected_signals(
        self, paths: list[str], test_files: frozenset[str] = frozenset()
    ) -> list[dict]:
        """Per affected file: hotspot verdict, health score, module, and whether it is a test.

        ``health_score`` and ``module`` stay ``None`` for a file health never
        scored; ``is_hotspot`` is ``None`` for a file with no git history row.
        A missing signal is never read as healthy or cold. ``is_test`` lets a
        screen count the tests a change reaches apart from the code it reaches.
        ``indexed`` is whether the index knows the file at all (a graph node, a
        git history row or a health row): a file new since the last index run
        has none of them, and a screen says so rather than calling it untested
        or unowned. A doc or config file the graph skips still has history.
        """
        from repowise.core.code_origin import origins_of

        if not paths:
            return []
        hotspot: dict[str, bool] = {}
        indexed: set[str] = set()
        health: dict[str, tuple[float | None, str | None]] = {}
        stored: dict[str, str | None] = {}
        # Chunked: a branch can reach thousands of files and SQLite caps bound
        # parameters per statement.
        for i in range(0, len(paths), 500):
            chunk = paths[i : i + 500]
            for path, is_hot in await self._session.execute(
                select(GitMetadata.file_path, GitMetadata.is_hotspot).where(
                    GitMetadata.repository_id == self._repo_id,
                    GitMetadata.file_path.in_(chunk),
                )
            ):
                hotspot[path] = bool(is_hot)
            for path, score, module, origin in await self._session.execute(
                select(
                    HealthFileMetric.file_path,
                    HealthFileMetric.score,
                    HealthFileMetric.module,
                    HealthFileMetric.code_origin,
                ).where(
                    HealthFileMetric.repository_id == self._repo_id,
                    HealthFileMetric.file_path.in_(chunk),
                )
            ):
                health[path] = (score, module)
                stored[path] = origin
            indexed.update(
                (
                    await self._session.execute(
                        select(GraphNode.node_id).where(
                            GraphNode.repository_id == self._repo_id,
                            GraphNode.node_id.in_(chunk),
                        )
                    )
                ).scalars()
            )
        origins = origins_of(paths, stored)
        return [
            {
                "path": p,
                "is_hotspot": hotspot.get(p),
                "health_score": health.get(p, (None, None))[0],
                "module": health.get(p, (None, None))[1],
                "is_test": p in test_files or origins[p] == "test",
                "indexed": p in indexed or p in hotspot or p in health,
            }
            for p in paths
        ]

    async def _changed_owners(self, changed_files: list[str], limit: int = 3) -> list[dict]:
        """Who owns the changed files themselves, most files first.

        Unlike :meth:`_recommend_reviewers`, which counts every affected file,
        this is the person who knows the code being changed: "owns 8 of the 12
        changed files" is a reason to ask; "owns 1,800 affected files" is not.
        """
        rows = await self._session.execute(
            select(
                GitMetadata.primary_owner_email, GitMetadata.primary_owner_name
            ).where(
                GitMetadata.repository_id == self._repo_id,
                GitMetadata.file_path.in_(changed_files[:500]),
            )
        )
        files: Counter[str] = Counter()
        names: dict[str, str] = {}
        for email, name in rows:
            if email:
                files[email] += 1
                if name:
                    names.setdefault(email, name)
        ranked = sorted(files, key=lambda e: (-files[e], e))
        people = [
            {**_addresses(emails), "name": names.get(emails[0]), "files": sum(files[e] for e in emails)}
            for emails in _by_person(ranked, names)
        ]
        return sorted(people, key=lambda p: (-p["files"], p["email"]))[:limit]

    async def _test_commands(self, test_impact: dict) -> list[str]:
        """The commands that run the recommended tests, one per runner."""
        tests = [r["test_id"] for r in test_impact.get("recommendations", [])]
        return await run_commands(
            self._session, self._repo_id, tests, test_impact.get("recommendations_total")
        )

    async def _cochange_warnings(
        self, changed_files: list[str], changed_set: set[str]
    ) -> list[dict]:
        """Return co-change partners of changed files that are NOT in the PR."""
        if not changed_files:
            return []

        res = await self._session.execute(
            select(GitMetadata).where(
                GitMetadata.repository_id == self._repo_id,
                GitMetadata.file_path.in_(changed_files),
            )
        )

        warnings = []
        for meta in res.scalars().all():
            for partner in parse_partners(meta.co_change_partners_json):
                partner_path, score = partner.file_path, partner.weight
                if partner_path not in changed_set:
                    warnings.append(
                        {
                            "changed": meta.file_path,
                            "missing_partner": partner_path,
                            "score": score,
                            "relationship_type": "co_change",
                            "direction": "undirected",
                            "evidence_kind": "historical",
                            "provenance": "git_history",
                            **({"support": partner.support} if partner.support else {}),
                        }
                    )

        warnings.sort(key=lambda x: -x["score"])
        return warnings

    async def _recommend_reviewers(
        self, affected_files: list[str], *, with_names: bool = False
    ) -> list[dict]:
        """Aggregate top owners of affected files; return top 5.

        *with_names* adds each owner's display name from git history, for a
        screen; off by default so the MCP reply keeps its size.
        """
        if not affected_files:
            return []

        res = await self._session.execute(
            select(GitMetadata).where(
                GitMetadata.repository_id == self._repo_id,
                GitMetadata.file_path.in_(affected_files),
            )
        )

        owner_files: dict[str, list[float]] = defaultdict(list)
        names: dict[str, str] = {}
        for meta in res.scalars().all():
            email = meta.primary_owner_email or ""
            pct = float(meta.primary_owner_commit_pct or 0.0)
            if email:
                owner_files[email].append(pct)
                if meta.primary_owner_name:
                    names.setdefault(email, meta.primary_owner_name)

        reviewers: list[dict[str, Any]] = []
        ranked = sorted(owner_files, key=lambda e: -len(owner_files[e]))
        for emails in _by_person(ranked, names):
            pcts = [pct for e in emails for pct in owner_files[e]]
            reviewers.append(
                {
                    **_addresses(emails),
                    "files": len(pcts),
                    "ownership_pct": round(sum(pcts) / len(pcts), 3),
                    **({"name": names.get(emails[0])} if with_names else {}),
                }
            )
        reviewers.sort(key=lambda x: (-int(x["files"]), -float(x["ownership_pct"])))
        return reviewers[:5]

    async def _find_test_gaps(self, affected_files: list[str]) -> list[str]:
        """The affected files nothing can be shown to test (:func:`untested_files`)."""
        return await untested_files(self._session, self._repo_id, affected_files)

    async def _test_impact(self, changed_files: list[str], exclude_spec: Any = None) -> dict:
        """Canonical measured + inferred test-impact population."""
        from repowise.core.analysis.test_impact import analyze_test_impact

        return await analyze_test_impact(
            self._session,
            self._repo_id,
            changed_files,
            repository_alias=self._repository_alias,
            exclude_spec=exclude_spec,
        )

    @staticmethod
    def _compute_overall_risk(
        direct_risks: list[dict],
        transitive_affected: list[dict],
    ) -> float:
        """Compute the uncalibrated structural-impact heuristic on 0-10.

        Per-file risk is ``pagerank * (1 + temporal_hotspot)`` — unbounded
        and pagerank-scaled (typically 0-0.3). The old ``min(raw * 100, 10)``
        normalisation clipped *everything*: the 0-1 breadth bonus alone
        scaled to 0-20 points, so any PR with >=20 transitive dependents —
        i.e. any PR touching a hotspot — reported exactly 10.0 and the score
        carried no information.

        Instead, squash the pagerank-scale file term through an exponential
        CDF onto 0-8 points (saturating only asymptotically) and let breadth
        add up to 2 points. Reference points for the file term:
        combined 0.01 -> ~0.8, 0.05 -> ~3.1, 0.1 -> ~5.1, 0.3 -> ~7.6.
        """
        if not direct_risks:
            return 0.0

        avg_direct = sum(r["structural_score"] for r in direct_risks) / len(direct_risks)
        max_direct = max(r["structural_score"] for r in direct_risks)
        breadth_bonus = min(len(transitive_affected) / 20.0, 1.0)  # 0-1

        combined = 0.5 * avg_direct + 0.5 * max_direct
        file_term = 8.0 * (1.0 - math.exp(-10.0 * combined))  # 0-8, asymptotic
        score = min(file_term + 2.0 * breadth_bonus, 10.0)
        return round(score, 2)
