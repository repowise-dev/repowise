"""Pure ranking rules for orientation entry points.

Candidacy — *may* this file be an entry point at all — lives in
:mod:`repowise.core.entry_candidacy`, which ingestion also reads. This module
owns the second question: given the candidates, which comes first?

The orientation entry-point list answers one question: *where does execution
start?* That is not the same as *what is most central?* Centrality signals
(PageRank, betweenness) reward fan-in — a widely-imported resolver hub scores
high precisely because everything depends on it, which makes it a sink, the
opposite of a front door. Ranking by centrality therefore floats infrastructure
glue (a language resolver's ``index.py``) above the real ``main.py``.

This module ranks candidates by execution-start evidence instead — a
conventional entry filename and a shallow path — and uses centrality only to
break ties. It is deliberately free of any DB/graph/LLM dependency so the
ordering can be unit-tested directly.

Every orientation surface also passes its list through
:func:`orientation_entry_points_view`, which sets build and CI tooling and
code outside production (test apps, samples) aside.

Three callable shapes, one rule: :func:`orientation_entry_points` for a
``RepoStructure``, :func:`rank_entry_point_paths` for bare paths, and
:func:`rank_entry_points` for callers holding centrality.

One ordering of entry points is deliberately not this one:
``tour.tour_landmark_paths`` orders by ``score_entry_points`` and truncates,
because it answers a *selection* question — which files are guaranteed a page —
and its score reads the ``is_entry_point`` flag itself, which this key never
sees. Sharing the key there would decide page selection on filename, depth and
centrality with the one direct piece of evidence dropped.

**Ranking cannot rescue bad candidacy.** ``spring-petclinic``'s
``PetClinicApplication.java`` carries no entry-style name, so no ordering over
the filename guesses could name it. Ingestion now flags a file that boots a
framework application (``entry_candidacy.boots_application``) and
``RepoStructure.application_mains`` carries it into the declared tier.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from pathlib import PurePosixPath
from typing import Any

from repowise.core.code_origin import path_origin
from repowise.core.entry_candidacy import (
    GLUE_STEMS,
    conventional_entry_stems,
    entry_point_depth,
)
from repowise.core.ids import is_external
from repowise.core.support_paths import is_example_project_path


def _name_bucket(path: str, conventional_stems: frozenset[str]) -> int:
    """0 = conventional entry name, 1 = neutral, 2 = generic glue stem.

    A program named for its folder is conventional too: a Go command's
    ``cmd/<name>/<name>.go`` and a Cargo binary's ``src/bin/<name>.rs`` are the
    toolchains' own layouts for a binary called ``<name>``.
    """
    pure = PurePosixPath(path)
    stem = pure.stem.lower()
    if stem in GLUE_STEMS:
        return 2
    if stem in conventional_stems or _toolchain_binary(pure.parts):
        return 0
    return 1


def _toolchain_binary(parts: tuple[str, ...]) -> bool:
    """``cmd/<name>/<name>.go`` or ``src/bin/<name>.rs``: a binary by layout."""
    if len(parts) >= 3 and parts[-3] == "cmd" and PurePosixPath(parts[-1]).stem == parts[-2]:
        return True
    return len(parts) >= 3 and parts[-2] == "bin" and parts[-3] == "src"


def entry_point_rank_key(
    path: str,
    *,
    pagerank: float = 0.0,
    betweenness: float = 0.0,
    conventional_stems: frozenset[str] = frozenset(),
    manifest_entries: frozenset[str] = frozenset(),
    reach: int = 0,
) -> tuple[int, int, int, int, float, str]:
    """Sort key for an entry-point candidate (ascending tuple = better entry).

    Most significant component first:

      0. **tier** — a file a package manifest names (``bin``, ``main``,
         ``exports["."]``, a console script) or that boots a framework
         application is declared, not guessed, so it outranks every filename
         guess. Example, demo and benchmark code (``is_example_project_path``) ranks
         after the system's own entries in either case: a sample's
         ``Main.java`` demonstrates the system rather than starting it.
      1. **name bucket** — a conventional entry name (``main``/``app``/``cli``/
         ``manage``/…) never loses to a generic glue stem (``index``/``mod``),
         and glue never outranks a real entry.
      2. **reach**, by order of magnitude — how many of the repository's
         files the candidate's imports lead to. Of a repo's many program mains
         the daemon that runs the product reaches most of it and a one-file
         helper tool almost none; a band, not the count, so a near tie still
         falls to depth. Zero (so inert) for callers that hold no graph.
      3. **path depth** — shallower first; a front door sits near its package
         root, so a deeply-nested module cannot outrank a shallow real entry.
      4. **centrality** (``pagerank + betweenness``), negated — a tiebreak only,
         since centrality rewards fan-in (backwards for an entry point).
      5. **path** — deterministic final tiebreak.
    """
    return (
        (0 if path in manifest_entries else 1) + (2 if is_example_project_path(path) else 0),
        _name_bucket(path, conventional_stems),
        -max(reach, 0).bit_length(),
        entry_point_depth(path),
        -(pagerank + betweenness),
        path,
    )


def rank_entry_point_paths(
    paths: Iterable[str],
    declared: frozenset[str] = frozenset(),
    reach: Mapping[str, int] | None = None,
) -> list[str]:
    """Rank bare paths, best entry first, with no centrality to break ties.

    The sibling for callers that hold a set or a query result rather than a
    ``RepoStructure``. Centrality is only a tiebreak between paths that already
    agree on name and depth, and the path component keeps the order total, so
    omitting it costs nothing but determinism-preserving arbitrariness.
    Callers that do hold centrality should use :func:`rank_entry_points`.
    *declared* is the tier-0 set :func:`entry_point_rank_key` reads.
    """
    stems = conventional_entry_stems()
    reach = reach or {}
    return sorted(
        paths,
        key=lambda p: entry_point_rank_key(
            p, conventional_stems=stems, manifest_entries=declared, reach=reach.get(p, 0)
        ),
    )


def execution_reach(graph_builder: Any, paths: Iterable[str]) -> dict[str, int]:
    """How many repository files each of *paths* reaches through its imports.

    Read off the file import graph (:meth:`file_subgraph`); external modules
    are not counted. Empty when there is no graph to read, which leaves the
    ranking as it is without one.
    """
    import networkx as nx

    subgraph = getattr(graph_builder, "file_subgraph", None)
    if subgraph is None:
        return {}
    graph = subgraph()
    nodes = graph.nodes
    scored = [p for p in paths if p in graph][:_REACH_CANDIDATES]
    return {
        path: sum(
            1
            for n in nx.descendants(graph, path)
            if nodes[n].get("node_type", "file") == "file" and not is_external(n)
        )
        for path in scored
    }


#: Candidates :func:`execution_reach` walks, in the order given (callers pass
#: them ranked without reach). Ceiling: one graph walk each, so a repository
#: with thousands of program mains ranks the rest without reach.
_REACH_CANDIDATES = 200


def orientation_entry_points(
    repo_structure: Any, *, limit: int | None = None, graph_builder: Any = None
) -> list[str]:
    """The repository's entry points, ordered the way every surface should show them.

    ``RepoStructure.entry_points`` arrives ``sorted()`` by path
    (``ingestion/traverser.py:480``) — deterministic, and meaningless as an
    orientation order. Lexicographic order puts ``.github/`` first, then
    ``apps/``, ``benchmarks/``, ``crates/``, ``docs/``; ``src/main.py`` sorts
    near the end. Six surfaces read that field. One ranked it and five took a
    raw prefix, so a truncated list showed whatever sorted first: PowerToys led
    its list with ``.github/scripts/telemetry-pr-check.js``, fastapi with a
    German docs page, pydantic with ``docs/index.md``.

    Ranked, not filtered — this function still holds no candidacy rule of its
    own. What changed is where candidacy runs: ``not_an_execution_start`` is
    now applied to the ingestion flag this list projects, so the input arrives
    already free of config files and deep glue leaves rather than carrying them
    to be demoted. That does cost the case this docstring used to argue: a deep
    ``packages/cli/src/index.ts`` was a genuine package front door that ranking
    kept and filtering loses. It was bought back deliberately, because the same
    flag also exempts a file from dead-code detection and the knowledge-graph
    curator was already dropping those paths outright, so the two surfaces
    disagreed about the same file. Ranking demotes glue that survives
    candidacy — a shallow ``cli/index.ts`` — below every real entry.

    The conventional-stem set is passed, which the overview's own call did
    not do — ``sorted(..., key=entry_point_rank_key)`` calls the key
    positionally, so its ``conventional_stems`` defaulted to empty. Without the
    set the key degenerates to "glue last, then shallowest first", and depth
    alone is a bad primary signal: measured on the 41 indexed repos it put a
    ``.github/scripts`` helper ahead of ``src/runner/main.cpp``.

    That measurement predates candidacy running at ingestion, and its other
    examples cannot recur: it also named ``packages/cli/README.md`` leading dub
    and ``src/main/docker/app.yml`` leading jhipster, and markdown and yaml are
    non-code languages that no longer reach this list at all. Ranking still
    needs the stem set — a neutrally-named code file at depth 1 would otherwise
    outrank ``src/runner/main.cpp`` on depth alone — but the case for it is now
    narrower than the numbers it was argued from.

    It is a net win and not a clean sweep. Of the 24 repos whose leader moved
    in that measurement, two got worse, and one of those is the stem set's own
    doing: osv-scalibr demotes ``binary/scalibr/scalibr.go``, the actual
    product binary, below ``linter/plugger/main.go``, because a binary named
    after its repo is not a conventional stem and ``main`` is. See the backlog.

    Ceiling, deliberate: no centrality is threaded through, so the
    ``pagerank`` / ``betweenness`` tiebreak :func:`entry_point_rank_key`
    accepts stays at zero. Every caller here holds a ``RepoStructure`` and not
    a graph, and it only separates paths that already agree on name and depth.

    What candidacy still does not cover, since ordering cannot fix it here:
    ``repo_structure.entry_points`` no longer carries
    ``.github/workflows/main.yml`` or ``README.md`` (both non-code languages),
    but it does still carry test files — the curator's adjacent-layer and
    support-path exclusions stay at the curator, where the layer map is. Same
    for the heuristic's own false positives: ``app`` is a generic entry stem,
    so a React ``src/components/App.tsx`` is published as an execution entry
    point, as is any ``run.py`` / ``server.ts`` at any depth.
    """
    paths = getattr(repo_structure, "entry_points", None) or []
    ranked = rank_entry_point_paths(
        paths,
        frozenset(getattr(repo_structure, "application_mains", None) or ()),
        execution_reach(graph_builder, rank_entry_point_paths(paths))
        if graph_builder is not None
        else None,
    )
    return ranked if limit is None else ranked[:limit]


def rank_entry_points(
    candidates: list[tuple[str, float, float]],
    conventional_stems: frozenset[str],
    manifest_entries: frozenset[str] = frozenset(),
    reach: Mapping[str, int] | None = None,
) -> list[str]:
    """Rank ``(path, pagerank, betweenness)`` candidates, best entry first."""
    reach = reach or {}
    return [
        path
        for path, _pr, _bt in sorted(
            candidates,
            key=lambda c: entry_point_rank_key(
                c[0],
                pagerank=c[1],
                betweenness=c[2],
                conventional_stems=conventional_stems,
                manifest_entries=manifest_entries,
                reach=reach.get(c[0], 0),
            ),
        )
    ]


#: Directories of build and CI tooling. Narrower than the layer map's tooling
#: tokens: a ``plugins/`` tree can be a runtime plugin system.
_TOOLING_DIRS = frozenset({"scripts", "docker"})


def orientation_entry_points_view(paths: Iterable[str]) -> list[str]:
    """*paths* in production code, without build and CI tooling (``scripts/``,
    ``docker/``) or hidden directories, order kept.

    A lint or gate script is a real entry point, so candidacy and dead code keep
    it, but it is not where a reader enters the system. Nor is code whose origin
    is not production: an app a test boots (litestar's ``test_apps/``), a sample
    (``aeron-samples/``) or a docs snippet. Nor is code under a hidden directory
    (``.github/``, an editor's ``.obsidian/plugins/`` in a test vault): tools
    and their config live there, never the system's own start. When nothing
    else is left, the list is returned whole rather than emptied.
    """
    paths = list(paths)
    runtime = [
        p
        for p in paths
        if not _TOOLING_DIRS & set(dirs := p.lower().split("/")[:-1])
        and not any(d.startswith(".") for d in dirs)
        and path_origin(p) == "production"
    ]
    return runtime or paths


#: The overview's own summary line, as its keyless template writes it.
_OVERVIEW_ENTRIES = re.compile(
    r"^`[^`\n]+` is [^\n]*?\bcodebase of \d+ files[^\n]*? Execution starts at "
    r"(`[^`\n]+`(?:, `[^`\n]+`)*)(?: and (\d+) other entry points?)?\.",
    re.MULTILINE,
)


def overview_names(content: str, entry_points: Iterable[str]) -> bool:
    """Whether an overview written without a model names some of *entry_points* and counts the rest.

    Their order is left out: it follows the import graph.
    """
    said = _OVERVIEW_ENTRIES.search(content)
    named = said[1][1:-1].split("`, `") if said else []
    now = set(entry_points)
    return now.issuperset(named) and len(now) == len(named) + int((said and said[2]) or 0)
