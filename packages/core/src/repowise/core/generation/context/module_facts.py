"""Structural facts for a module page, as data the model reads, not bullets.

A module page used to receive its material as a dozen bulleted lists (key files,
dependencies, owners, health counts) and returned a page shaped like them. The
facts here are what a reader needs to understand how the module works: its
parts and the import edges between them, its key files, exact source for its
central symbols and signatures for the rest (both chosen and budgeted by
``module_excerpts``), what it depends on and what depends on it, and, for a
module that hosts an operation, one traced execution flow through it. A page
whose parts have pages of their own also gets what each of those pages opens
with, so it maps the parts instead of re-documenting them. Tests that import
the module, its change history, its decisions and any README beside its code
are what a note on changing it safely is written from. They are handed to the
model as one JSON object, together with the diagram the module's shape calls for.

Paths are relative to the module's base directory, which is how a reader thinks
about the module and how the page cites them; :func:`module_base` is the one
place that decides the base, so the sources lint resolves them the same way.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from pathlib import PurePosixPath
from typing import Any, NamedTuple

from repowise.core.analysis.execution_flows import rank_by_importance
from repowise.core.fsutils import strip_dir_prefix as relative_to
from repowise.core.ids import is_external
from repowise.core.ingestion.skipped_files import read_skipped_files
from repowise.core.ingestion.symbol_identity import file_of_symbol

# The diagram stays small enough to read without zooming.
_MAX_PARTS = 9
_MAX_PART_EDGES = 12
_MAX_EDGE_NAMES = 4
_MAX_KEY_FILES = 12
_MAX_NEIGHBOURS = 6
_MAX_NEIGHBOUR_NAMES = 6
_MAX_DECISIONS = 6
_MAX_DECISION_CHARS = 300
_MAX_TESTS = 8
_MAX_TEST_NAMES = 4
_MAX_GIT_FILES = 4
_MAX_FLOW_STEPS = 10
_MAX_EXTERNAL = 8
_MAX_UNREAD = 5
# A traced flow earns a sequence diagram only when it starts here and enough
# of it runs here: a flow merely passing through says little about the module.
_MIN_FLOW_STEPS_INSIDE = 3
_MIN_FLOW_STEPS = 4
# Package entry files that re-export their siblings. Their import edges point
# at every part and turn a diagram into a star, so the diagram leaves them out.
_BARREL_STEMS = frozenset({"index", "__init__", "mod", "lib"})
CONNECTIONS_HEADING = "How it connects"
_CALLABLE = frozenset({"function", "method"})
# What marks a test, by the last part of the decorator's name: JUnit ``@Test`` and
# ``@ParameterizedTest``, NUnit ``[Test]``, xUnit ``[Fact]``, MSTest ``[TestMethod]``, Rust ``#[tokio::test]``.
_TEST_MARK = re.compile(
    r"[@#\[\s]*(?:\w+(?:\.|::))*(?!Before|After)(?:test|\w*(?:Test|_test|rstest)|\w*TestMethod|TestCase\w*|\w*Fact|\w*Theory)\b(?!\.|::)"
)


class ModuleBudget(NamedTuple):
    """What a module page may read and how long it may run."""

    excerpt_tokens: int
    per_file: int
    words: tuple[int, int]


#: The budget every style but the default keeps: one size for every module. The
#: excerpt tokens are shared with the Public API, which claims them first.
_FIXED_BUDGET = ModuleBudget(10_000, 3, (500, 800))


def module_budget(files: int, own_files: int, full: bool) -> ModuleBudget:
    """The default style's budget grows with the module; other styles keep a fixed one.

    Code is read from the files the page owns directly (a map page whose parts
    have pages of their own reads little), and the prose budget follows the
    whole module: about 700 words for a few files, up to 1100 for hundreds.
    """
    if not full:
        return _FIXED_BUDGET
    hi = min(1100, 50 * round((700 + 30 * math.sqrt(files)) / 50))
    return ModuleBudget(min(15_000, 4_000 + 700 * own_files), 4, (hi - 200, hi))


def module_base(files: Iterable[str]) -> str:
    """The deepest directory holding every one of *files*, ``""`` for the root."""
    parents = [PurePosixPath(f).parent.parts for f in files]
    if not parents:
        return ""
    common: list[str] = []
    for level in zip(*parents, strict=False):
        if len(set(level)) != 1:
            break
        common.append(level[0])
    return "/".join(common)


def _part_of(path: str, base: str) -> str:
    """The module part a file belongs to: its first segment below *base*."""
    rest = relative_to(path, base)
    head, _, tail = rest.partition("/")
    return f"{head}/" if tail else head


def _area(path: str) -> str:
    """How a file outside the module is named: its directory."""
    parent = str(PurePosixPath(path).parent)
    return "(root)" if parent == "." else f"{parent}/"


def _import_edges(graph: Any, members: set[str]) -> Iterable[tuple[str, str, dict]]:
    for source in sorted(members):
        if source not in graph:
            continue
        for _, target, data in graph.out_edges(source, data=True):
            if data.get("edge_type") == "imports":
                yield source, target, data


def _flow_steps(
    flows: Sequence[Any], graph: Any, members: set[str], base: str
) -> list[dict[str, str]]:
    """The most important traced flow that starts in this module and runs in it, as steps.

    Importance is :func:`rank_by_importance`, the order every page picks its
    flow by: the operation that drives the most code. Ranking by the parts a
    flow crosses instead drew a niche command on the CLI page because its one
    path happened to touch more directories than the main commands did.
    """
    best = next(
        (
            flow
            for flow in rank_by_importance(flows)
            if _runs_here(list(getattr(flow, "trace", []) or []), members)
        ),
        None,
    )
    if best is None:
        return []
    steps = []
    for node in best.trace[:_MAX_FLOW_STEPS]:
        file, _, symbol = node.partition("::")
        data = graph.nodes[node] if node in graph else {}
        inside = file in members
        if steps and steps[-1]["call"] == (data.get("name") or symbol or file):
            continue  # the same call back to back is one step
        steps.append(
            {
                "call": data.get("name") or symbol or file,
                "file": relative_to(file, base) if inside else file,
                "part": _part_of(file, base) if inside else f"outside: {_area(file)}",
            }
        )
    return steps


def _runs_here(trace: Sequence[str], members: set[str]) -> bool:
    """Whether a trace starts in the module and enough of it stays there to draw."""
    inside = sum(1 for n in trace if file_of_symbol(n) in members)
    return (
        bool(trace)
        and file_of_symbol(trace[0]) in members
        and inside >= _MIN_FLOW_STEPS_INSIDE
        and len(trace) >= _MIN_FLOW_STEPS
    )


def connections_markdown(facts: dict[str, Any]) -> str | None:
    """The page's "How it connects" section, from the import graph rather than prose.

    A model asked for this paragraph restated the opening and listed neighbour
    names it read from these same two fields; rendering the fields directly
    says the same thing exactly, and costs no tokens. ``None`` for a module
    with no neighbours, so the section is left out rather than left empty.
    """
    lines = [
        f"- {label}: "
        + ", ".join(_area_ref(row["area"]) for row in facts.get(key) or ())
        + (f" and {more} more" if (more := facts.get(f"{key}_not_shown")) else "")
        for key, label in (("used_by", "Used by"), ("depends_on", "Depends on"))
        if facts.get(key)
    ]
    return "\n".join(lines) or None


def _area_ref(area: str) -> str:
    return "the repository root" if area == "(root)" else f"`{area}`"


def _ranked(counts: Counter[Any]) -> list[tuple[Any, int]]:
    """Highest count first, ties by key: the facts are part of the prompt, and a
    prompt that changes between runs defeats reuse of the page written from it."""
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))


def _public_api(rows: Sequence[dict]) -> list[dict]:
    """The assembler's budgeted Public API: rows with a signature in full, then
    the names past the budget grouped by file, so every name costs one word."""
    full = [
        {k: e[k] for k in ("name", "kind", "file", "signature", "doc", "alias_of") if e.get(k)}
        for e in rows
        if e.get("signature")
    ]
    bare: dict[str, list[str]] = {}
    for e in rows:
        if not e.get("signature"):
            alias = f" (another name for {e['alias_of']})" if e.get("alias_of") else ""
            bare.setdefault(e["file"], []).append(e["name"] + alias)
    return full + [{"file": f, "names": names} for f, names in bare.items()]


def _is_hub(part_edges: Counter[tuple[str, str]], parts: Sequence[str], has_entry: bool) -> bool:
    """A module run from one place: an entry point, or one part importing most others."""
    if has_entry:
        return True
    reach: dict[str, set[str]] = defaultdict(set)
    for a, b in part_edges:
        reach[a].add(b)
    needed = max(3, math.ceil(0.6 * (len(parts) - 1)))
    return any(len(targets) >= needed for targets in reach.values())


def _part_resolver(base: str, child_pages: Sequence[dict]) -> Any:
    """How a file is assigned to a part: the title of the child page holding it, else
    its first segment below *base*.

    A page whose parts have pages of their own draws and tabulates those pages,
    so the edges between parts are the edges between the pages a reader opens,
    under the names the reader sees.
    """
    roots = sorted(
        ((c["path"].rstrip("/") + "/", c.get("title") or c["path"]) for c in child_pages if c.get("path")),
        key=lambda rt: len(rt[0]),
        reverse=True,
    )

    def part(path: str) -> str:
        return next((t for r, t in roots if path.startswith(r)), None) or _part_of(path, base)

    return part


def _importers(graph: Any, members: set[str]) -> tuple[Counter[str], dict[str, Counter[str]]]:
    """Directories outside the module that import it, with the names they import."""
    used_by: Counter[str] = Counter()
    names: dict[str, Counter[str]] = defaultdict(Counter)
    for target in sorted(members):
        if target not in graph:
            continue
        for source, _, data in graph.in_edges(target, data=True):
            if (
                data.get("edge_type") == "imports"
                and source not in members
                and "::" not in source
                and not graph.nodes[source].get("is_test")
            ):
                used_by[_area(source)] += 1
                names[_area(source)].update(data.get("imported_names") or ())
    return used_by, names


def _neighbours(counts: Counter[str], names: dict[str, Counter[str]]) -> list[dict]:
    """The busiest neighbouring directories, each with the names most imported across."""
    rows = []
    for area, n in _ranked(counts)[:_MAX_NEIGHBOURS]:
        row: dict[str, Any] = {"area": area, "imports": n}
        rows.append(row | _top_names(names.get(area, Counter()), _MAX_NEIGHBOUR_NAMES))
    return rows


def _top_names(counts: Counter[str], limit: int) -> dict[str, Any]:
    """The names most imported, and how many the cut leaves out."""
    names = [name for name, _ in _ranked(counts)]
    row: dict[str, Any] = {"names": names[:limit]} if names else {}
    if len(names) > limit:
        row["more_names"] = len(names) - limit
    return row


def _code_shown(path: str, ctx: Any) -> dict[str, str]:
    """What the page saw of a key file, when that is less than some of its code.

    Said beside the name: a file known by its name alone was described from it.
    """
    if any(e["file"] == path for e in ctx.code_excerpts):
        return {}
    listed = any(line.startswith(f"`{path}`: ``") for line in ctx.declared_files)
    return {"code": "signatures only" if listed else "not shown"}


def _clip(text: str) -> str:
    text = " ".join((text or "").split())
    if len(text) <= _MAX_DECISION_CHARS:
        return text
    return text[:_MAX_DECISION_CHARS].rsplit(" ", 1)[0] + "..."


def symbol_weight(
    graph: Any,
    files: Iterable[str],
    flows: Sequence[Any] = (),
    symbol_index: dict[str, list[tuple[Any, dict]]] | None = None,
) -> dict[str, int]:
    """How much other code runs through each symbol of *files*.

    Each call from another file counts once, and each traced flow the symbol
    sits on counts twice: the code an operation passes through is the code a
    reader needs to see first. *symbol_index* (``build_symbol_index``) spares a
    scan of every graph node per call.
    """
    members = set(files)
    weight: Counter[str] = Counter()
    for flow in flows:
        weight.update(
            {n: 2 for n in set(getattr(flow, "trace", ()) or ()) if file_of_symbol(n) in members}
        )
    if graph is not None:
        weight.update(_outside_calls(graph, members, symbol_index))
    return {k: v for k, v in weight.items() if v}


def _outside_calls(
    graph: Any,
    members: set[str],
    symbol_index: dict[str, list[tuple[Any, dict]]] | None = None,
) -> Counter[str]:
    """Calls into each symbol of *members* from another file."""
    calls: Counter[str] = Counter()
    if symbol_index is not None:
        nodes: Iterable[tuple[Any, dict]] = (
            entry for path in members for entry in symbol_index.get(path, ())
        )
    else:
        nodes = graph.nodes(data=True)
    for node, data in nodes:
        own = data.get("file_path")
        if data.get("node_type") != "symbol" or own not in members:
            continue
        calls[node] = sum(
            1
            for src, _, d in graph.in_edges(node, data=True)
            if d.get("edge_type") == "calls" and file_of_symbol(str(src)) != own
        )
    return calls


def _test_importers(graph: Any, members: Iterable[str]) -> Counter[str]:
    """Test files that import the module, with how many of its files each imports."""
    counts: Counter[str] = Counter()
    for target in sorted(set(members)):
        if graph is not None and target in graph:
            counts.update(
                source
                for source, _, data in graph.in_edges(target, data=True)
                if data.get("edge_type") == "imports" and graph.nodes[source].get("is_test")
            )
    return counts


def importing_tests(graph: Any, members: Iterable[str], parsed: Any) -> list[dict]:
    """Test files that import the module, most imports first, with a few test names."""
    out: list[dict] = []
    for path, _ in _ranked(_test_importers(graph, members))[:_MAX_TESTS]:
        names = _test_names(getattr((parsed or {}).get(path), "symbols", ()))
        row: dict[str, Any] = {"file": path, "tests": names[:_MAX_TEST_NAMES] or "names not known"}
        if len(names) > _MAX_TEST_NAMES:
            row["more_tests"] = len(names) - _MAX_TEST_NAMES
        out.append(row)
    return out


def _test_names(symbols: Iterable[Any]) -> list[str]:
    """The tests of a file: functions named ``test*`` or marked as one, else any ``test*`` symbol."""
    named = [s for s in symbols if s.name.lower().startswith("test") or _is_marked_test(s)]
    return [s.name for s in named if s.kind in _CALLABLE] or [s.name for s in named]


def _is_marked_test(symbol: Any) -> bool:
    return symbol.kind in _CALLABLE and any(_TEST_MARK.match(d) for d in symbol.decorators)


def files_not_read(repo_path: Any, members: Iterable[str]) -> tuple[list[dict], int]:
    """Files beside the module's own that indexing left out, and how many past the cap.

    The page's file list holds only what was read, so a bundle skipped for its
    size would otherwise look as if it did not exist.
    """
    held = {str(PurePosixPath(m).parent) for m in members}
    rows = [
        {"file": f.path, "size": f.size, "reason": f.reason}
        for f in read_skipped_files(repo_path)
        if str(PurePosixPath(f.path).parent) in held
    ]
    return rows[:_MAX_UNREAD], max(0, len(rows) - _MAX_UNREAD)


def git_activity(files: Sequence[str], git_meta_map: Any, base: str) -> dict[str, Any]:
    """Commits in 90 days across the module, and the files changes and bug fixes cluster in."""
    metas = [git_meta_map[f] for f in files if git_meta_map and f in git_meta_map]

    def top(key: str) -> list[dict]:
        rows = [m for m in metas if int(m.get(key) or 0) > 0]
        rows.sort(key=lambda m: (-int(m[key]), m.get("file_path", "")))
        return [
            {"file": relative_to(m.get("file_path", ""), base), key: int(m[key])}
            for m in rows[:_MAX_GIT_FILES]
        ]

    out = {
        "commits_90d": sum(int(m.get("commit_count_90d") or 0) for m in metas),
        "most_changed_90d": top("commit_count_90d"),
        "most_bug_fixes": top("prior_defect_count"),
    }
    return {k: v for k, v in out.items() if v}


def build_module_facts(
    ctx: Any,
    file_contexts: Sequence[Any],
    graph: Any,
    flows: Sequence[Any] = (),
) -> dict[str, Any]:
    """The JSON-ready facts a module page is written from."""
    if graph is None:
        import networkx as nx

        graph = nx.DiGraph()
    members = set(ctx.files)
    base = module_base(ctx.files)
    part_of = _part_resolver(base, ctx.child_pages)
    by_part: Counter[str] = Counter(part_of(f) for f in ctx.files)

    part_edges: Counter[tuple[str, str]] = Counter()
    edge_names: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
    depends_on: Counter[str] = Counter()
    depends_names: dict[str, Counter[str]] = defaultdict(Counter)
    for source, target, data in _import_edges(graph, members):
        if target in members:
            if PurePosixPath(source).stem in _BARREL_STEMS:
                continue
            pair = (part_of(source), part_of(target))
            if pair[0] != pair[1]:
                part_edges[pair] += 1
                edge_names[pair].update(data.get("imported_names") or ())
        elif "::" not in target and not is_external(target):
            depends_on[_area(target)] += 1
            depends_names[_area(target)].update(data.get("imported_names") or ())
    used_by, used_names = _importers(graph, members)

    # The busiest parts, so a wide module still draws a readable diagram.
    weight: Counter[str] = Counter()
    for (a, b), n in part_edges.items():
        weight[a] += n
        weight[b] += n
    parts = sorted(by_part, key=lambda p: (-weight[p], -by_part[p], p))[:_MAX_PARTS]
    shown = set(parts)
    edges = [
        {"from": a, "to": b, "imports": n, **_top_names(edge_names[(a, b)], _MAX_EDGE_NAMES)}
        for (a, b), n in _ranked(part_edges)
        if a in shown and b in shown
    ][:_MAX_PART_EDGES]

    flow = _flow_steps(flows, graph, members, base)
    hub = _is_hub(part_edges, parts, bool(ctx.entry_points))
    # Parts only earn a flowchart when enough of them are connected; isolated
    # boxes tell a reader nothing an ordinary list would not.
    connected = {p for e in edges for p in (e["from"], e["to"])}
    if flow and hub:
        diagram = "sequenceDiagram"
    elif len(connected) >= 3 and len(edges) >= 2:
        diagram = "flowchart"
    else:
        diagram = "sequenceDiagram" if flow else "none"

    # A map page lists only the files no part page covers; the parts speak for the rest.
    covered = tuple(c["path"].rstrip("/") + "/" for c in ctx.child_pages if c.get("path"))
    ranked = sorted(
        (fc for fc in file_contexts if not (covered and fc.file_path.startswith(covered))),
        key=lambda fc: (-fc.pagerank_score, fc.file_path),
    )
    key_files = [
        {
            "path": relative_to(fc.file_path, base),
            "summary": (ctx.file_summaries.get(fc.file_path) or "").strip(),
            "entry_point": fc.is_entry_point,
            **_code_shown(fc.file_path, ctx),
        }
        for fc in ranked[:_MAX_KEY_FILES]
    ]

    facts: dict[str, Any] = {
        "module": ctx.title,
        "base_directory": base or "(repository root)",
        "language": ctx.language,
        "files": len(ctx.files),
        "shape": "hub" if hub else "parts",
        "diagram": diagram,
        "parts": [{"part": p, "files": by_part[p]} for p in parts],
        "parts_not_shown": max(0, len(by_part) - len(parts)),
        "imports_between_parts": edges,
        "imports_between_parts_not_shown": len(part_edges) - len(edges),
        "traced_flow": flow,
        "key_files": key_files,
        "key_files_not_shown": len(ranked) - len(key_files),
        "files_not_read": [
            {k: v for k, v in {**f, "file": relative_to(f["file"], base)}.items() if v}
            for f in ctx.files_not_read
        ],
        "files_not_read_not_shown": ctx.files_not_read_omitted,
        "entry_points": [relative_to(p, base) for p in ctx.entry_points],
        "public_api": _public_api(ctx.public_api),
        "public_api_not_listed": ctx.public_api_omitted,
        "code_excerpts": [{**e, "file": relative_to(e["file"], base)} for e in ctx.code_excerpts],
        "declared": ctx.declared_files,
        "other_symbols_by_name_only": [
            {**row, "file": relative_to(row["file"], base)} for row in ctx.unshown_symbols
        ],
        "more_files_with_other_symbols": ctx.unshown_symbols_omitted,
        "depends_on": _neighbours(depends_on, depends_names),
        "depends_on_not_shown": max(0, len(depends_on) - _MAX_NEIGHBOURS),
        "used_by": _neighbours(used_by, used_names),
        "used_by_not_shown": max(0, len(used_by) - _MAX_NEIGHBOURS),
        "external_systems": [s["name"] for s in ctx.external_systems[:_MAX_EXTERNAL]],
        "external_systems_not_shown": max(0, len(ctx.external_systems) - _MAX_EXTERNAL),
        "decisions": [
            {
                "title": d.get("title", ""),
                "decision": _clip(d.get("decision", "")),
                "why": _clip(d.get("rationale", "")),
            }
            for d in ctx.decision_records[:_MAX_DECISIONS]
        ],
        "decisions_not_shown": max(0, len(ctx.decision_records) - _MAX_DECISIONS),
        "child_pages": ctx.child_pages,
        "packages": [p["path"] for p in ctx.packages],
        "readmes": ctx.readmes,
        "tests": ctx.tests,
        "tests_not_shown": max(0, len(_test_importers(graph, members)) - _MAX_TESTS),
        "change_history": ctx.git_activity,
    }
    # Empty keys are noise the model has to read past.
    return {k: v for k, v in facts.items() if v not in ([], "", None, 0)}
