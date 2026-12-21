"""The curated knowledge graph's canonical tour (curation phase 3).

An execution-flow walk over the curated layers, or a structural walk when the
import graph cannot support flow claims.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

from repowise.core.analysis.kg_inputs import (
    _dominant_language,
    _file_import_edges,
    _file_nodes,
    _is_barrel,
)
from repowise.core.analysis.knowledge_graph import KnowledgeGraphResult, _slugify
from repowise.core.code_origin import path_origin
from repowise.core.generation.layers import (
    ADJACENT_LAYERS,
    DOCS_TOOLING_LAYER,
    compute_layer_order,
    infer_layer,
)
from repowise.core.generation.tour import (
    DEFAULT_MAX_STOPS,
    _bfs_depths,
    build_tour,
    select_hotspot_stop,
)
from repowise.core.ids import is_external
from repowise.core.ingestion.languages.registry import REGISTRY as _LANG_REGISTRY
from repowise.core.support_paths import is_support_path

# A folder is a test tree when at least this share of its code is tests:
# ``tests/`` keeps its fixtures and helpers, ``src/`` holding both is not one.
_TEST_TREE_SHARE = 0.8

# Honest-degradation thresholds. Density is import edges per dominant-language
# file; resolution is internal targets over all targets. Repos below the file
# floor skip the density check, since density on a tiny repo is noise. Low
# density indicts the resolver only when resolution is also weak: a
# require-light but well-resolved graph narrates honestly.
_FLOW_DENSITY_FLOOR = 2.0
_FLOW_RESOLUTION_FLOOR = 0.7
_STRUCTURAL_DENSITY_FLOOR = 0.3
_MODE_MIN_FILES = 25


def _graph_mode(dominant_lang: str, lang_by_path: dict[str, str], graph_builder: Any) -> str:
    """Classify how much the import graph can honestly claim.

    ``flow``       — full resolver support and healthy density: the tour may
                     narrate execution flow.
    ``sparse``     — partial support, or full support with suspiciously low
                     density: BFS still walks, but reasons must not blame
                     files for the resolver's gaps.
    ``structural`` — no resolver (or a near-edgeless graph): no execution
                     claims at all; the tour walks the repo's structure.
    """
    support = _LANG_REGISTRY.import_support_for(dominant_lang)
    if support == "none":
        return "structural"
    dom_files = {p for p, lang in lang_by_path.items() if lang == dominant_lang}
    if not dom_files:
        return "structural"
    counts = _import_target_counts(graph_builder, dom_files)
    if counts is None:  # pragma: no cover - defensive
        return "flow" if support == "full" else "sparse"
    return _mode_from_imports(support, len(dom_files), *counts)


def _mode_from_imports(support: str, file_count: int, internal: int, external: int) -> str:
    """The graph mode implied by import density and resolution rate."""
    total = internal + external
    resolution = (internal / total) if total else 0.0
    if file_count < _MODE_MIN_FILES:
        return _small_repo_mode(support, total, resolution)
    density = total / file_count
    if density < _STRUCTURAL_DENSITY_FLOOR:
        return "structural"
    # Partial-tier languages are judged on their real density and resolution,
    # exactly like full-tier ones.
    if density < _FLOW_DENSITY_FLOOR and resolution < _FLOW_RESOLUTION_FLOOR:
        return "sparse"
    return "flow"


def _small_repo_mode(support: str, total: int, resolution: float) -> str:
    # Density is unmeasurable on tiny repos, but resolution is not: a
    # partial-tier repo whose imports resolve cleanly must not have its
    # tour blame "incomplete import resolution" just for being small.
    if support == "full" or (total and resolution >= _FLOW_RESOLUTION_FLOOR):
        return "flow"
    return "sparse"


def _import_target_counts(graph_builder: Any, sources: set[str]) -> tuple[int, int] | None:
    """``(internal, external)`` import-target counts from *sources*, or None on error."""
    internal = external = 0
    try:
        for src, dst, data in graph_builder.graph().edges(data=True):
            if (data or {}).get("edge_type") != "imports" or src not in sources:
                continue
            if isinstance(dst, str) and is_external(dst):
                external += 1
            else:
                internal += 1
    except Exception:  # pragma: no cover - defensive
        return None
    return internal, external


def _readme_rank(path: str) -> tuple[int, int, int, str]:
    """Sort key for README candidates: lower is better.

    Shallowest first (the repo-root one), then the primary README over
    translations (``README.md`` / ``README`` / ``README.rst`` before
    ``README.de.md``), then the shorter name, then the path for a stable order.
    """
    pure = PurePosixPath(path)
    name = pure.name.lower()
    depth = len(pure.parts) - 1
    # "readme" or "readme.<ext>" is primary; "readme.<lang>.<ext>" is a translation.
    primary = 0 if name.count(".") <= 1 else 1
    return (depth, primary, len(name), path)


def _readme_overview_node(kg: KnowledgeGraphResult) -> dict | None:
    """The best root-level README/overview file node, if one exists."""
    candidates = []
    for n in _file_nodes(kg):
        path = n["filePath"]
        name = PurePosixPath(path).name.lower()
        depth = len(PurePosixPath(path).parts) - 1
        if name.startswith("readme") and depth <= 1:
            candidates.append(n)
    if not candidates:
        return None
    return min(candidates, key=lambda n: _readme_rank(n["filePath"]))


def _structural_walk(
    universe: list[str], ctx: _TourContext, graph_builder: Any, project_name: str = ""
) -> tuple[list[str], dict[str, str]]:
    """Anchor + directory faces for repos with no usable import graph.

    No execution-flow claims: the anchor is ranked by whatever evidence
    exists (PageRank over the full graph — co-change/dynamic edges included
    — then fan-in, shallowness, path), never alphabetically-first-by-luck;
    the walk visits the largest top-level code areas, one face each. Every
    reason says what the evidence is and what is missing.
    """
    code = _structural_code(universe, ctx.type_by_path)
    if not code:
        return [], {}

    fan_in: Counter[str] = Counter()
    for _src, dst in _file_import_edges(graph_builder):
        fan_in[dst] += 1
    display = _language_display_name(ctx.dominant_lang)

    # Conventional names trump raw connectivity: an entry-named file
    # (application.ex, Main.hs) or the project-named module (the
    # library-main convention) is where a reader starts.
    entry_names = _LANG_REGISTRY.entry_point_names()
    project_stem = (project_name or "").lower()
    anchor = min(
        code,
        key=lambda p: (
            not _is_conventional_anchor(p, entry_names, project_stem),
            -ctx.pagerank.get(p, 0.0),
            -fan_in.get(p, 0),
            len(PurePosixPath(p).parts),
            p,
        ),
    )
    reasons = {anchor: _structural_anchor_reason(anchor, entry_names, project_stem, display)}
    walk = [anchor]
    for face, reason in _directory_faces(code, anchor, ctx.pagerank):
        reasons[face] = reason
        walk.append(face)
    return walk, reasons


def _structural_code(universe: list[str], type_by_path: dict[str, str]) -> list[str]:
    # Manifests (mix.exs, setup.py) are code-shaped but describe the
    # project rather than implement it — never the place to start reading.
    manifests = _LANG_REGISTRY.manifest_filenames()
    return [
        p
        for p in universe
        if type_by_path.get(p) not in {"config", "document"}
        and PurePosixPath(p).name not in manifests
    ]


def _language_display_name(lang: str) -> str:
    spec = _LANG_REGISTRY.get(lang)
    return spec.display_name if spec else (lang or "this language")


def _is_conventional_anchor(path: str, entry_names: frozenset[str], project_stem: str) -> bool:
    pp = PurePosixPath(path)
    return pp.name in entry_names or (bool(project_stem) and pp.stem.lower() == project_stem)


def _structural_anchor_reason(
    anchor: str, entry_names: frozenset[str], project_stem: str, display: str
) -> str:
    if PurePosixPath(anchor).name in entry_names:
        return (
            f"Named like an entry file — the conventional place {display} "
            "execution starts. Import analysis isn't supported for "
            f"{display} yet, so the walk follows the repo's structure."
        )
    if _is_conventional_anchor(anchor, entry_names, project_stem):
        return (
            "Named after the project — by convention the library's main "
            f"module. Import analysis isn't supported for {display} yet, "
            "so the walk follows the repo's structure."
        )
    return (
        "The best-connected file by the evidence available (change "
        f"history and references). Import analysis isn't supported for "
        f"{display} yet, so the walk follows the repo's structure."
    )


def _directory_faces(
    code: list[str], anchor: str, pagerank: dict[str, float]
) -> list[tuple[str, str]]:
    """One ``(face, reason)`` per top-level code area, largest area first."""
    groups: dict[str, list[str]] = defaultdict(list)
    for p in code:
        if p == anchor:
            continue
        parts = PurePosixPath(p).parts
        groups[parts[0] if len(parts) > 1 else "."].append(p)

    faces: list[tuple[str, str]] = []
    for d in sorted(groups, key=lambda d: (-len(groups[d]), d)):
        face = min(
            groups[d],
            key=lambda p: (-pagerank.get(p, 0.0), len(PurePosixPath(p).parts), p),
        )
        n = len(groups[d])
        label = "the repository root" if d == "." else f"{d}/"
        count = f"{n} code files live here" if n != 1 else "1 code file lives here"
        faces.append((face, f"The face of {label} — {count}."))
    return faces


def _import_groups(graph_builder: Any) -> dict[str, list[list[str]]]:
    """Imports edges grouped per source by originating import statement.

    A resolver fan-out (Go/JVM package import → every file in the package)
    emits many edges that share one source and identical ``imported_names``
    — semantically ONE import relationship.
    """
    keyed: dict[tuple[str, tuple[str, ...]], list[str]] = defaultdict(list)
    try:
        for src, dst, data in _internal_edges(graph_builder, frozenset({"imports"})):
            names = tuple(sorted(data.get("imported_names") or ())) or (dst,)
            keyed[(src, names)].append(dst)
    except Exception:  # pragma: no cover - defensive
        return {}
    groups: dict[str, list[list[str]]] = defaultdict(list)
    for (src, _names), targets in keyed.items():
        groups[src].append(targets)
    return groups


def _internal_edges(
    graph_builder: Any, edge_types: frozenset[str]
) -> Iterator[tuple[str, str, dict]]:
    """Repo-internal edges of *edge_types*; untyped edges count as imports."""
    for src, dst, data in graph_builder.graph().edges(data=True):
        if not (isinstance(src, str) and isinstance(dst, str)):
            continue
        if data.get("edge_type", "imports") not in edge_types:
            continue
        # Stdlib/external imports say nothing about where a walk can
        # go; only repo-internal relationships count.
        if not (is_external(src) or is_external(dst)):
            yield src, dst, data


def _anchor_fanout_rank(graph_builder: Any) -> dict[str, int]:
    """Per-file count of distinct import *relationships* (fan-outs = 1).

    The walk's anchor claims "its imports fan out the widest" — that must
    mean import statements, not resolver edge multiplicity, or one Go
    package import (15 sibling edges) out-ranks a file with a dozen real
    dependencies and the anchor lands alphabetically-by-luck.
    """
    return {src: len(target_groups) for src, target_groups in _import_groups(graph_builder).items()}


def _drop_extra_barrels(paths: list[str], barrels: set[str], keep: int = 1) -> list[str]:
    """Return *paths* with all but the first *keep* re-export barrels removed.

    A barrel (``index.ts`` / ``__init__.py``) re-exports a package's public
    surface; one such stop orients a reader, but five identical "re-export hub"
    stops are noise that crowds out real code. *paths* is in execution/BFS-depth
    order, so the first barrel kept is the shallowest. Dropping the rest before
    the budget truncation lets real code files beyond the budget slide up.
    """
    out: list[str] = []
    kept = 0
    for p in paths:
        if p in barrels:
            if kept >= keep:
                continue
            kept += 1
        out.append(p)
    return out


def _curate_tour(
    kg: KnowledgeGraphResult,
    parsed_files: list[Any],
    graph_builder: Any,
    hotspot_commits: dict[str, int] | None = None,
) -> list[dict] | None:
    """Build one canonical, execution-flow tour over the curated layers.

    Keeps the deterministic :func:`build_tour` ordering — README/overview
    first, then the entry points and their import neighbourhood walking inward
    (BFS depth) — so the tour follows how the program actually runs, not an
    abstract stack walk. Layer coverage is preserved by *swapping* redundant
    same-layer stops for representatives of uncovered runtime layers, never by
    re-sorting the walk. Adjacent layers (tests) take no walk slots: the suite
    gets a single closing stop before infrastructure. Step reasons state
    evidence (entry point, import depth, layer anchor), not stack position.
    Every step carries a ``layer_id`` mapping it to a curated layer; the LLM
    may later rewrite step *prose* only.
    """
    file_nodes = _file_nodes(kg)
    if not file_nodes:
        return None

    ctx = _TourContext.build(kg, file_nodes, parsed_files, graph_builder)
    # How much may the tour honestly claim? Exported additively so
    # consumers (UI, harness) can see the degradation level.
    kg.project["graph_mode"] = ctx.graph_mode

    readme = _readme_overview_node(kg)
    overview_target = readme["filePath"] if readme is not None else None
    walk_universe = _walk_universe(ctx, overview_target)
    project_name = kg.project.get("name") or "repository"
    base = _base_tour(
        ctx,
        parsed_files,
        graph_builder,
        walk_universe,
        project_name,
        entry_paths=kg.project.get("entry_points"),
    )

    overview, infra, base_code = _split_base_tour(base)
    if not overview:
        overview_target = None

    test_home = _test_home(ctx)
    budget = max(0, DEFAULT_MAX_STOPS - len(overview) - (test_home is not None) - len(infra))

    if ctx.graph_mode == "structural":
        # Structure, not flow: evidence-ranked anchor + one face per
        # top-level code area. No layer-coverage swaps — the directory walk
        # IS the diversity, and "most depended-on" claims need edges.
        walk, reasons = _structural_walk(walk_universe, ctx, graph_builder, project_name)
        flow = _FlowWalk(walk=walk[:budget], structural_reasons=reasons)
    else:
        flow = _flow_walk(
            ctx, base, base_code, walk_universe, overview_target, budget, hotspot_commits
        )

    # --- Assemble the exported tour --------------------------------------
    tour: list[dict] = []
    if overview:
        tour.append(_overview_step(overview[0], readme, ctx.file_layers))
    walk_steps, max_depth = _walk_steps(flow, base_code, ctx, first_order=len(tour) + 1)
    tour.extend(walk_steps)
    if test_home is not None:
        tour.append(_test_home_step(test_home, ctx, order=len(tour) + 1, depth=max_depth + 1))
    tour.extend(_infra_steps(infra, ctx, first_order=len(tour) + 1))
    return tour


def _split_base_tour(base: list[Any]) -> tuple[list[Any], list[Any], dict[str, Any]]:
    """``build_tour``'s overview stops, infra stops, and code stops by path."""
    overview = [s for s in base if s.kind == "overview"]
    infra = [s for s in base if s.kind == "infra"]
    base_code = {s.target_path: s for s in base if s.kind == "code"}
    return overview, infra, base_code


def _walk_universe(ctx: _TourContext, overview_target: str | None) -> list[str]:
    """Files the walk may visit.

    The README is the overview stop, so it stays out of the walk. Tests and
    examples are excluded before build_tour spends its step budget on them,
    and so is code whose origin is not production (a ``scripts/`` gate,
    generated code) unless nothing else is left.
    """
    universe = [
        p
        for p in ctx.paths
        if p != overview_target and not ctx.off_the_walk(p) and not _in_dot_dir(p)
    ]
    production = [p for p in universe if path_origin(p) == "production"]
    return production or universe


def _base_tour(
    ctx: _TourContext,
    parsed_files: list[Any],
    graph_builder: Any,
    walk_universe: list[str],
    project_name: str,
    *,
    entry_paths: list[str] | None,
) -> list[Any]:
    """:func:`build_tour`'s overview, execution-ordered code and infra stops.

    The walk opens on *entry_paths*, the curated entry points, so the tour and
    every other orientation surface name the same ways in.
    """
    # In structural mode the BFS walk is withheld entirely (a fake flow over
    # a near-edgeless graph is a lie); build_tour still selects the overview
    # and infra stops.
    return build_tour(
        parsed_files,
        ctx.pagerank,
        _file_import_edges(graph_builder),
        file_page_paths=[] if ctx.graph_mode == "structural" else walk_universe,
        # Infra files (Docker/CI/etc.) close the tour; everything else is code.
        infra_paths=[p for p in ctx.paths if ctx.type_by_path.get(p) in {"service", "pipeline"}],
        repo_name=project_name,
        max_stops=DEFAULT_MAX_STOPS,
        graph_mode=ctx.graph_mode,
        anchor_rank=_anchor_fanout_rank(graph_builder),
        entry_paths=entry_paths,
    )


@dataclass
class _TourContext:
    """Per-file facts every stage of the tour reads."""

    paths: list[str]
    type_by_path: dict[str, str]
    lang_by_path: dict[str, str]
    code_langs: list[str]
    dominant_lang: str
    graph_mode: str
    file_layers: dict[str, str]
    order: list[str]
    pagerank: dict[str, float]
    imports: dict[str, list[str]]  # repo-internal import adjacency
    barrels: set[str]
    by_layer: dict[str, list[str]]

    def off_the_walk(self, path: str) -> bool:
        """Tests and support files (examples, fixtures) never take a walk slot."""
        return self.file_layers.get(path) in ADJACENT_LAYERS or is_support_path(path)

    @classmethod
    def build(
        cls,
        kg: KnowledgeGraphResult,
        file_nodes: list[dict],
        parsed_files: list[Any],
        graph_builder: Any,
    ) -> _TourContext:
        paths = [n["filePath"] for n in file_nodes]
        type_by_path = {n["filePath"]: n.get("type", "file") for n in file_nodes}
        lang_by_path = {n["filePath"]: (n.get("language") or "").lower() for n in file_nodes}
        code_langs = [
            lang
            for p, lang in lang_by_path.items()
            if lang and type_by_path.get(p) not in {"config", "document"}
        ]
        dominant_lang = _dominant_language(code_langs)
        graph_mode = _graph_mode(dominant_lang, lang_by_path, graph_builder)
        file_layers = {p: infer_layer(p, lang_by_path.get(p)) for p in paths}
        import_edges = _file_import_edges(graph_builder)
        order = compute_layer_order(file_layers, import_edges)

        pagerank = graph_builder.pagerank() or {}
        barrels = {
            pf.file_info.path
            for pf in parsed_files
            if getattr(pf, "file_info", None) and _is_barrel(pf)
        }
        by_layer: dict[str, list[str]] = defaultdict(list)
        for p in paths:
            by_layer[file_layers[p]].append(p)
        return cls(
            paths=paths,
            type_by_path=type_by_path,
            lang_by_path=lang_by_path,
            code_langs=code_langs,
            dominant_lang=dominant_lang,
            graph_mode=graph_mode,
            file_layers=file_layers,
            order=order,
            pagerank=pagerank,
            imports=_internal_adjacency(import_edges),
            barrels=barrels,
            by_layer=by_layer,
        )


def _internal_adjacency(import_edges: list[tuple[str, str]]) -> dict[str, list[str]]:
    """``src -> [dst, ...]`` over repo-internal import edges."""
    imports: dict[str, list[str]] = defaultdict(list)
    for src, dst in import_edges:
        if not (is_external(src) or is_external(dst)):
            imports[src].append(dst)
    return imports


@dataclass(frozen=True)
class _TestHome:
    """Where the tests live: the folder holding the most of them."""

    path: str  # "" for the repository root
    tests_here: int
    tests_total: int
    folders_elsewhere: int  # other folders holding the rest
    is_tree: bool  # a test tree (``tests/``) rather than tests beside the code


def _test_home(ctx: _TourContext) -> _TestHome | None:
    """The folder that stands for the test suite, or None without tests.

    The largest test tree (a folder whose code is at least
    :data:`_TEST_TREE_SHARE` tests, and whose parent is not one) wins; with
    none, tests sit beside the code they verify and the folder holding the
    most of them stands in. A folder, never one file: no single test file
    is the suite. Test means ``code_origin`` test.
    """
    code = [p for p in ctx.paths if ctx.type_by_path.get(p) not in {"config", "document"}]
    tests = {p for p in code if path_origin(p) == "test"}
    if not tests:
        return None
    trees, tests_under = _test_trees(code, tests)
    if trees:
        home = min(trees, key=lambda d: (-tests_under[d], d.count("/"), d))
        here = {p for p in tests if p.startswith(f"{home}/")}
    else:
        beside = Counter(_parent_folder(p) for p in tests)
        home = min(beside, key=lambda d: (-beside[d], d.count("/"), d))
        here = {p for p in tests if _parent_folder(p) == home}
    return _TestHome(
        path=home,
        tests_here=len(here),
        tests_total=len(tests),
        folders_elsewhere=len({_parent_folder(p) for p in tests - here}),
        is_tree=bool(trees),
    )


def _test_trees(code: list[str], tests: set[str]) -> tuple[set[str], Counter[str]]:
    """The outermost test trees among *code*'s folders, and tests per folder."""
    tests_under: Counter[str] = Counter()
    code_under: Counter[str] = Counter()
    for p in code:
        for folder in _folders_above(p):
            code_under[folder] += 1
            tests_under[folder] += p in tests
    trees = {d for d, n in tests_under.items() if n >= _TEST_TREE_SHARE * code_under[d]}
    return {d for d in trees if _parent_folder(d) not in trees}, tests_under


def _folders_above(path: str) -> list[str]:
    """``a/b/c.py`` -> ``["a", "a/b"]``; the root is not a folder here."""
    parts = PurePosixPath(path).parts[:-1]
    return ["/".join(parts[: i + 1]) for i in range(len(parts))]


def _parent_folder(path: str) -> str:
    parent = PurePosixPath(path).parent.as_posix()
    return "" if parent == "." else parent


def _in_dot_dir(path: str) -> bool:
    """Dot-dir tooling (``.github/``, ``.vscode/``) never stands in the walk."""
    return PurePosixPath(path).parts[0].startswith(".")


@dataclass
class _FlowWalk:
    """The code stops of the tour and how each one got there."""

    walk: list[str]
    swapped_depth: dict[str, int] = field(default_factory=dict)  # rep -> depth of its slot
    hotspot_added: str | None = None  # churn hotspot given a reserved slot
    structural_reasons: dict[str, str] = field(default_factory=dict)  # structural-mode stops


def _flow_walk(
    ctx: _TourContext,
    base: list[Any],
    base_code: dict[str, Any],
    walk_universe: list[str],
    overview_target: str | None,
    budget: int,
    hotspot_commits: dict[str, int] | None,
) -> _FlowWalk:
    """build_tour's execution order, trimmed to the budget and diversified.

    The walk = build_tour's execution order minus adjacent-layer stops and
    example programs (documentation-by-code, not the system), truncated up
    front so later swaps land inside the kept window.
    """
    code_order = _flow_code_order(ctx, base, overview_target)
    # A churn hotspot off the import path earns one reserved slot, picked from
    # the whole code universe; without git history the map is empty.
    hotspot_path = _hotspot_stop(ctx, walk_universe, hotspot_commits)
    reserve = 1 if (hotspot_path is not None and hotspot_path not in code_order[:budget]) else 0
    flow = _FlowWalk(walk=code_order[: max(0, budget - reserve)])

    seeds = [s.target_path for s in base if s.kind == "code" and s.depth == 0]
    reached = _bfs_depths(seeds, ctx.imports, set(walk_universe))
    _diversify_layers(flow, ctx, reached, overview_target)

    # Spend the reserved slot last so layer-coverage swaps keep priority.
    if reserve and hotspot_path is not None and hotspot_path not in flow.walk:
        flow.walk.append(hotspot_path)
        flow.hotspot_added = hotspot_path
    return flow


def _flow_code_order(ctx: _TourContext, base: list[Any], overview_target: str | None) -> list[str]:
    walk_all = [
        s.target_path
        for s in base
        if s.kind == "code"
        and s.target_path != overview_target
        and not ctx.off_the_walk(s.target_path)
    ]
    # One re-export barrel earns a stop; the rest are demoted so real code
    # fills the budget instead of a run of identical "public surface" hubs.
    return _drop_extra_barrels(walk_all, ctx.barrels)


def _hotspot_stop(
    ctx: _TourContext, walk_universe: list[str], hotspot_commits: dict[str, int] | None
) -> str | None:
    if not hotspot_commits:
        return None
    hotspot_pool = [
        p
        for p in walk_universe
        if p not in ctx.barrels
        and ctx.file_layers.get(p) not in ADJACENT_LAYERS
        and ctx.type_by_path.get(p) not in {"config", "document"}
    ]
    return select_hotspot_stop(hotspot_pool, hotspot_commits)


def _diversify_layers(
    flow: _FlowWalk,
    ctx: _TourContext,
    reached: dict[str, int],
    overview_target: str | None,
) -> None:
    """Trade the walk's last redundant same-layer stops for faces of uncovered layers.

    The walk keeps its execution order; the faces follow it in the layers'
    dependency order (callers before what they call), so the tour reads from
    the way in, along the flow, down to the layers underneath. *reached* is
    each file's import depth from the entry points. Faces take at most half
    the walk, so the flow from the entry points keeps the other half; the
    largest layers get them first.
    """
    walk = flow.walk
    seen_layers, redundant_positions = _layer_repeats(walk, ctx)
    # An entry point stays however many share its layer.
    redundant_positions = [i for i in redundant_positions if reached.get(walk[i]) != 0]
    faces: dict[str, str] = {}
    for layer in ctx.order:
        if layer in seen_layers or layer in ADJACENT_LAYERS or layer == DOCS_TOOLING_LAYER:
            continue
        face = _layer_face(layer, ctx, walk, overview_target, reached)
        if face is not None:
            faces[layer] = face
    room = min(len(redundant_positions), len(walk) // 2)
    kept = set(sorted(faces, key=lambda layer: -len(ctx.by_layer[layer]))[:room])
    chosen = [faces[layer] for layer in ctx.order if layer in kept]
    for face in chosen:
        flow.swapped_depth[face] = reached[face]
    dropped = set(redundant_positions[len(redundant_positions) - len(chosen) :])
    flow.walk = [p for i, p in enumerate(walk) if i not in dropped] + chosen


def _layer_repeats(walk: list[str], ctx: _TourContext) -> tuple[set[str], list[int]]:
    """The layers *walk* covers, and the positions that repeat a covered layer."""
    seen_layers: set[str] = set()
    redundant_positions: list[int] = []
    for i, p in enumerate(walk):
        layer = ctx.file_layers.get(p)
        if layer in seen_layers:
            redundant_positions.append(i)
        else:
            seen_layers.add(layer)
    return seen_layers, redundant_positions


def _layer_face(
    layer: str,
    ctx: _TourContext,
    walk: list[str],
    overview_target: str | None,
    reached: dict[str, int],
) -> str | None:
    """Where the walk enters *layer*: its code file fewest imports from the
    entry points, or None when the entry points never reach it.

    Not its most depended-on file, which is a sink (a shared widget, a
    helpers module) and says least about what the layer does.
    """
    manifest_names = _LANG_REGISTRY.manifest_filenames()
    taken = {*walk, overview_target}
    candidates = _code_only(
        [
            p
            for p in ctx.by_layer.get(layer, [])
            if p in reached and p not in taken and _may_face_a_layer(p, ctx, manifest_names)
        ],
        ctx,
    )
    if not candidates:
        return None
    return min(candidates, key=lambda p: (reached[p], -ctx.pagerank.get(p, 0.0), p))


def _code_only(paths: list[str], ctx: _TourContext) -> list[str]:
    infra_langs = _LANG_REGISTRY.infra_languages()
    return [
        p
        for p in paths
        if ctx.type_by_path.get(p) not in {"config", "document"}
        and ctx.lang_by_path.get(p) not in infra_langs
    ]


def _may_face_a_layer(path: str, ctx: _TourContext, manifest_names: frozenset[str]) -> bool:
    """Support files, re-export shells, dot-dir tooling, manifests and code
    whose origin is not production never face a layer."""
    if is_support_path(path) or path in ctx.barrels or _in_dot_dir(path):
        return False
    if path_origin(path) != "production":
        return False
    return PurePosixPath(path).name not in manifest_names


def _overview_step(overview: Any, readme: dict | None, file_layers: dict[str, str]) -> dict:
    ov = overview.as_dict()
    ov["order"] = 1
    if readme is not None:
        ov["target_path"] = readme["filePath"]
        ov["title"] = PurePosixPath(readme["filePath"]).name
        ov["layer_id"] = f"layer:{_slugify(file_layers[readme['filePath']])}"
    else:
        ov["layer_id"] = None
    return ov


def _walk_steps(
    flow: _FlowWalk,
    base_code: dict[str, Any],
    ctx: _TourContext,
    *,
    first_order: int,
) -> tuple[list[dict], int]:
    """The walk's code steps, and the deepest import depth among them."""
    steps: list[dict] = []
    max_depth = 0
    for order_n, p in enumerate(flow.walk, start=first_order):
        layer = ctx.file_layers.get(p, "")
        depth, reason = _walk_step_basis(p, layer, flow, base_code)
        if p in ctx.barrels:
            # A re-export shell may seed the walk (imports genuinely fan out
            # from it), but it must not claim to be an execution entry point.
            reason = "A re-export hub — the package's public surface fans out from here."
        max_depth = max(max_depth, depth)
        steps.append(
            {
                "order": order_n,
                "target_path": p,
                "page_type": "file_page",
                "title": PurePosixPath(p).name,
                "depth": depth,
                "kind": "code",
                "reason": reason,
                "layer_id": f"layer:{_slugify(layer)}",
            }
        )
    return steps, max_depth


def _walk_step_basis(
    path: str,
    layer: str,
    flow: _FlowWalk,
    base_code: dict[str, Any],
) -> tuple[int, str]:
    """``(depth, reason)`` for one walk stop, by how it earned its place."""
    if path in flow.structural_reasons:
        # Import depth is meaningless without an import graph.
        return 0, flow.structural_reasons[path]
    if path in flow.swapped_depth:
        depth = flow.swapped_depth[path]
        imports = "1 import" if depth == 1 else f"{depth} imports"
        return depth, f"Where the walk reaches the {layer} layer, {imports} from where it starts."
    if path == flow.hotspot_added:
        return 0, (
            "A top churn hotspot — one of the most frequently changed files "
            "in the repo; worth understanding early."
        )
    step = base_code.get(path)
    if step is None:  # pragma: no cover - walk paths come from base or swaps
        return 0, f"A key {layer} file on the walk from the entry points."
    return step.depth, step.reason


def _test_home_step(home: _TestHome, ctx: _TourContext, *, order: int, depth: int) -> dict:
    """The tour's closing stop on the tests: their folder, and how many live there."""
    label = f"{home.path}/" if home.path else "the repository root"
    n, total, elsewhere = home.tests_here, home.tests_total, home.folders_elsewhere
    if not home.is_tree:
        reason = (
            f"The test suite sits beside the code it verifies: {label} holds "
            f"the most test files ({n} of {total})."
        )
    elif n == total:
        reason = f"The test suite: all {total} test files sit under {label}."
    else:
        folders = "1 other folder" if elsewhere == 1 else f"{elsewhere} other folders"
        reason = (
            f"The test suite: {label} holds {n} of the {total} test files; "
            f"the rest sit in {folders}."
        )
    return {
        "order": order,
        "target_path": home.path or ".",
        "page_type": "module_page",
        "title": label,
        "depth": depth,
        "kind": "code",
        "reason": reason,
        "layer_id": f"layer:{_slugify('Test')}",
    }


def _infra_steps(infra: list[Any], ctx: _TourContext, *, first_order: int) -> list[dict]:
    steps: list[dict] = []
    for order_n, s in enumerate(infra, start=first_order):
        step = s.as_dict()
        step["order"] = order_n
        step["layer_id"] = f"layer:{_slugify(ctx.file_layers.get(s.target_path, 'Config'))}"
        steps.append(step)
    return steps
