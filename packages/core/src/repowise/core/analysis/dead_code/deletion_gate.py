"""Deletion readiness: the one rule that decides ``safe_to_delete``.

Confidence ranks a finding; deletion readiness is a promise that removing it
breaks nothing. Every reason a finding can never carry that promise lives
here, so the analyzer and every read-time consumer give the same answer. The
gate only withholds: it never raises confidence, never changes a tier, and
never turns ``safe_to_delete`` on.

Two entry points share one predicate (:func:`_blockers`):

- :func:`apply_deletion_gate` runs once at the end of an analysis, with the
  graph and repository root in hand, and writes an evidence line for each
  reason it withholds a finding.
- :func:`effective_safe_to_delete` re-derives the flag for a stored row from
  its columns alone (rows written before a reason existed). Reasons that need
  the graph cannot fire there; the stored flag already carries them.
"""

from __future__ import annotations

import os
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ...code_origin import code_origin, path_origin
from ...ingestion.symbol_identity import file_of_symbol
from .constants import _WEAK_RESOLVER_LANGUAGES
from .decorator_rules import unknown_mark, written_marks
from .dynamic_markers import read_source_text
from .risk_factors import REVIEW_ONLY_KINDS, SAFE_CONFIDENCE_THRESHOLD, path_risk_factors

if TYPE_CHECKING:
    from ...ingestion.open_calls import OpenCalls

#: Above this share of guessed call edges, a language's graph in this repo is
#: mostly name matches, so a missing edge says little. See the measurement in
#: :func:`weak_resolution_languages`.
WEAK_GUESSED_SHARE = 0.5


@dataclass(frozen=True)
class FindingView:
    """The fields of a finding (or stored row) the gate reads."""

    kind: str | None
    file_path: str
    confidence: float
    export_only: bool = False
    runs_at_load: bool = False
    symbol_name: str | None = None
    start_line: int | None = None


@dataclass(frozen=True)
class GateFacts:
    """Repository facts the graph-backed reasons read, built once per analysis.

    The default (no graph) is the read-time view: graph reasons cannot fire
    there, and the stored flag already carries them.
    """

    repo_root: str | os.PathLike[str] | None = None
    #: ``{file path: language}`` for every file node; None without a graph.
    file_languages: Mapping[str, str] | None = None
    #: ``{language: why its resolution is weak in this repo}``.
    weak_languages: Mapping[str, str] = field(default_factory=dict)
    #: ``{file path: why a framework may load it by convention}``.
    convention_loaded: Mapping[str, str] = field(default_factory=dict)
    #: ``{(file path, symbol name, first line): why an open call may run it}``.
    maybe_called: Mapping[tuple[str, str, int | None], str] = field(default_factory=dict)
    #: ``{(file path, symbol name, first line): what its unknown mark says}``.
    marked: Mapping[tuple[str, str, int | None], str] = field(default_factory=dict)

    @classmethod
    def from_graph(
        cls,
        graph: Any,
        ready: list[Any],
        repo_root: Any | None = None,
        open_calls: OpenCalls | None = None,
        source_map: dict[str, bytes] | None = None,
        looked_for: AbstractSet[str] = frozenset(),
    ) -> GateFacts:
        """Facts for the findings in *ready* (those still deletion-ready)."""
        file_languages = {
            path: (graph.nodes[path].get("language") or "") if graph.has_node(path) else ""
            for path in {f.file_path for f in ready}
        }
        # Deferred: the ingestion package imports analysis modules at load time.
        from ...ingestion.framework_facts import convention_load_reasons

        repo_files = {n for n, d in graph.nodes(data=True) if d.get("node_type") == "file"}
        return cls(
            repo_root=repo_root,
            file_languages=file_languages,
            weak_languages=weak_resolution_languages(graph, set(file_languages.values())),
            convention_loaded=(
                convention_load_reasons(repo_root, file_languages, repo_files)
                if repo_root is not None
                else {}
            ),
            maybe_called=_maybe_called(graph, file_languages, open_calls),
            marked=_marked(graph, ready, file_languages, source_map, repo_root, looked_for),
        )


Blocker = Callable[[FindingView, GateFacts], str | None]


def _base_reason(view: FindingView, _facts: GateFacts) -> str | None:
    """The ladder's own bar: kind, confidence and runtime-load path risk."""
    if view.kind in REVIEW_ONLY_KINDS:
        return f"A {view.kind} finding is a review candidate, never deletion-ready"
    if view.confidence < SAFE_CONFIDENCE_THRESHOLD:
        return (
            f"Confidence {view.confidence:.2f} is below the deletion-ready bar "
            f"{SAFE_CONFIDENCE_THRESHOLD:.2f}"
        )
    if factors := path_risk_factors(view.file_path):
        return f"Path carries a runtime-load risk factor ({', '.join(factors)})"
    return None


def _docs_example_reason(view: FindingView, facts: GateFacts) -> str | None:
    # A docs site can include a snippet by line range (Writerside, mkdocs
    # snippets), so no importer is not evidence that nothing reads it.
    origin = (
        path_origin(view.file_path)
        if facts.repo_root is None
        else code_origin(view.file_path, repo_root=facts.repo_root)
    )
    if origin != "docs_example":
        return None
    return (
        "Documentation or example code: a docs build can include it by path or "
        "line range, so it is not deletion-ready"
    )


def _export_only_reason(view: FindingView, _facts: GateFacts) -> str | None:
    if not view.export_only:
        return None
    return "Only the export is unused: remove the export, not the symbol"


def _load_time_reason(view: FindingView, _facts: GateFacts) -> str | None:
    if not view.runs_at_load:
        return None
    return (
        "Its declaration calls something when the module loads (a registration, "
        "a side effect), so deleting it is not proven safe"
    )


def _weak_language_reason(view: FindingView, facts: GateFacts) -> str | None:
    if facts.file_languages is None:
        return None
    # Fails closed: a file the graph does not place in a language has no
    # resolution evidence to rest on.
    language = facts.file_languages.get(view.file_path)
    if not language:
        return "Its language is unknown to the graph, so no importer is not proof of disuse"
    return facts.weak_languages.get(language)


#: The kinds that claim a file or a public name is unused. A private symbol's
#: use is decided inside its file, whatever loads the file.
_CONVENTION_KINDS = frozenset({"unreachable_file", "unused_export"})


def _convention_load_reason(view: FindingView, facts: GateFacts) -> str | None:
    if view.kind not in _CONVENTION_KINDS:
        return None
    return facts.convention_loaded.get(view.file_path)


def _open_call_reason(view: FindingView, facts: GateFacts) -> str | None:
    return facts.maybe_called.get((view.file_path, view.symbol_name or "", view.start_line))


def _mark_reason(view: FindingView, facts: GateFacts) -> str | None:
    return facts.marked.get((view.file_path, view.symbol_name or "", view.start_line))


def _marked(
    graph: Any,
    ready: list[Any],
    languages: Mapping[str, str],
    source_map: dict[str, bytes] | None,
    repo_root: Any | None,
    looked_for: AbstractSet[str],
) -> dict[tuple[str, str, int | None], str]:
    """The *ready* findings that carry, or have a member that carries, a mark not known inert."""
    by_file: dict[str, list[Any]] = defaultdict(list)
    for finding in ready:
        by_file[finding.file_path].append(finding)
    fragments = _partial_marks(graph, ready)
    found: dict[tuple[str, str, int | None], str] = {}
    for path, findings in by_file.items():
        symbols = [graph.nodes[node] for node in graph.successors(path)] if path in graph else []
        placed = [(d.get("start_line") or 0, m) for d in symbols for m in d.get("decorators") or ()]
        read = partial(read_source_text, path, str(Path(repo_root or "") / path), source_map)
        try:
            placed += written_marks(path, languages[path], read)
            unread = None
        except OSError:
            unread = "Its source could not be read, so what marks it carries is unknown"
        file_marks = _PlacedMarks(symbols, placed)
        for finding in findings:
            name = finding.symbol_name or ""
            marks = file_marks.carried_by(name, finding.start_line, finding.end_line)
            marks += fragments.get(name, ())
            mark = unknown_mark(languages[path], marks, looked_for)
            line = f"Carries {mark}, which something may look for" if mark else unread
            if line:
                found[path, name, finding.start_line] = line
    return found


class _PlacedMarks:
    """The ``(line, mark)`` pairs of one file, and which of them a declaration carries."""

    def __init__(self, symbols: list[dict], placed: list[tuple[int, str]]) -> None:
        self._placed = sorted(placed)
        self._edges = [0]
        self._members: dict[str, list[tuple[int | None, int | None]]] = defaultdict(list)
        for data in symbols:
            span = data.get("start_line"), data.get("end_line")
            self._edges += [line for line in span if line]
            self._members[data.get("parent_name") or ""].append(span)
        self._edges.sort()

    def carried_by(self, name: str, first: int | None, last: int | None) -> list[str]:
        """The marks on *name*, declared at *first* to *last*, or on one of its members."""
        reaches = {self._reach(first, last)}
        # A member can stand elsewhere: in a Rust ``impl``, or below a C++ class.
        reaches.update(
            self._reach(*span)
            for span in self._members.get(name, ())
            if None in (first, last, *span) or not first <= span[0] <= span[1] <= last
        )
        return [
            mark
            for start, end in reaches
            for _line, mark in self._placed[
                bisect_left(self._placed, (start, "")) : bisect_left(self._placed, (end + 1, ""))
            ]
        ]

    def _reach(self, first: int | None, last: int | None) -> tuple[int, float]:
        """The lines a mark of the declaration at *first* to *last*, or inside it, stands on.

        Some parsers start a declaration below its marks, so the reach begins where the symbol
        before it ends, or the one around it begins.
        """
        if first is None or last is None:
            return 1, float("inf")
        return self._edges[max(bisect_left(self._edges, first) - 1, 0)] + 1, last


def _partial_marks(graph: Any, ready: list[Any]) -> dict[str, list[str]]:
    """``{type name: marks}`` over every fragment of the .NET partial types in *ready*.

    By name alone, wherever the files are: too wide a type only withholds.
    """
    names = {f.symbol_name for f in ready if f.file_path.endswith((".cs", ".vb"))}
    marks: dict[str, list[str]] = defaultdict(list)
    split: set[str] = set()
    for _, data in graph.nodes(data=True) if names else ():
        for name in names.intersection((data.get("name"), data.get("parent_name"))):
            marks[name] += data.get("decorators") or ()
        if data.get("name") in names and "partial" in (data.get("modifiers") or ()):
            split.add(data["name"])
    return {name: marks[name] for name in split}


def _maybe_called(
    graph: Any, paths: Iterable[str], open_calls: OpenCalls | None
) -> dict[tuple[str, str, int | None], str]:
    """The symbols of *paths* that a call the graph could not settle may run."""
    found: dict[tuple[str, str, int | None], str] = {}
    for path in paths if open_calls is not None else ():
        unread = path in open_calls.unread_files
        for symbol in graph.successors(path) if path in graph else ():
            node = graph.nodes[symbol]
            if unread and "name" in node:
                # Ceiling: the callers in its own file. One broken file says nothing of
                # the names in all the others.
                found[path, node["name"], node.get("start_line")] = (
                    "The calls in its file could not all be read, so one of them may run it"
                )
                continue
            for call in open_calls.reaching(symbol) if "name" in node else ():
                # Code inside the symbol goes with it.
                if call.caller == symbol or call.caller.startswith(f"{symbol}::"):
                    continue
                found[path, node["name"], node.get("start_line")] = (
                    f"A call that could not be resolved may run it: '{call.name}' at "
                    f"{file_of_symbol(call.caller)}:{call.line}"
                )
                break
    return found


#: Every reason a finding is never deletion-ready, in evidence order.
_BLOCKERS: tuple[Blocker, ...] = (
    _base_reason,
    _docs_example_reason,
    _export_only_reason,
    _load_time_reason,
    _mark_reason,
    _convention_load_reason,
    _weak_language_reason,
    _open_call_reason,
)


def _blockers(view: FindingView, facts: GateFacts) -> list[str]:
    return [line for check in _BLOCKERS if (line := check(view, facts))]


def effective_safe_to_delete(
    confidence: float,
    file_path: str,
    stored_safe: bool = True,
    kind: str | None = None,
) -> bool:
    """Whether a stored finding is deletion-ready, from its columns alone.

    Monotonic: never True when ``stored_safe`` is False, so it is safe to
    apply to rows persisted before a reason existed.
    """
    if not stored_safe:
        return False
    view = FindingView(kind=kind, file_path=file_path or "", confidence=float(confidence or 0.0))
    return not _blockers(view, GateFacts())


def weak_resolution_languages(graph: Any, languages: Iterable[str]) -> dict[str, str]:
    """Languages whose import or call resolution in this repo is weak evidence.

    Two sources, both already reported elsewhere: the languages the file pass
    holds weak (``_WEAK_RESOLVER_LANGUAGES``: import support short of ``full``,
    or file edges that miss common shapes) and this repo's call-resolution
    basis, the per-language call edges and guessed share ``get_dead_code`` reports as
    ``call_resolution_basis``, computed here over edges whose origin is
    recorded. Fails closed: a language with no such edge is unknown, so weak.
    """
    # Deferred: the ingestion package imports analysis modules at load time.
    from ...ingestion.languages.registry import REGISTRY
    from ...ingestion.resolution_basis import call_origins_by_language, guessed_share

    origins = call_origins_by_language(graph)
    weak: dict[str, str] = {}
    for language in set(languages) - {""}:
        # An edge with no origin (an older or rehydrated graph) is not known
        # to be resolved, so it stays out of both sides of the share.
        known = {o: n for o, n in origins.get(language, {}).items() if o is not None}
        reason = _weakness(language, REGISTRY.import_support_for(language), guessed_share(known))
        if reason:
            weak[language] = reason
    return weak


def _weakness(language: str, support: str, share: float | None) -> str | None:
    if support != "full":
        return (
            f"Imports in {language} are resolved with known gaps "
            f"(import support: {support}), so no importer is not proof of disuse"
        )
    if language in _WEAK_RESOLVER_LANGUAGES:
        return f"Imports in {language} miss common live shapes, so no importer is not proof of disuse"
    if share is None:
        return (
            f"No {language} call edge in this repository has a recorded resolution, "
            "so how well its references resolve is unknown"
        )
    if share > WEAK_GUESSED_SHARE:
        return (
            f"{share:.0%} of {language} call edges in this repository are name "
            "matches rather than resolved bindings, so no reference is not proof of disuse"
        )
    return None


def apply_deletion_gate(
    findings: list[Any],
    graph: Any,
    repo_root: Any | None = None,
    open_calls: OpenCalls | None = None,
    source_map: dict[str, bytes] | None = None,
    looked_for: AbstractSet[str] = frozenset(),
) -> list[Any]:
    """Withhold ``safe_to_delete`` from every finding a reason blocks.

    *looked_for* names marks this repository's own scans read, inert elsewhere.

    Each withheld finding gets the reasons as evidence lines. The repository
    facts are built only when some finding is still deletion-ready. Mutates
    in place and returns the same list.
    """
    ready = [f for f in findings if f.safe_to_delete]
    if not ready:
        return findings
    facts = GateFacts.from_graph(graph, ready, repo_root, open_calls, source_map, looked_for)
    for finding in ready:
        reasons = _blockers(_view_of(finding), facts)
        if reasons:
            finding.safe_to_delete = False
            finding.evidence.extend(_new_lines(finding.evidence, reasons))
    return findings


def _view_of(finding: Any) -> FindingView:
    return FindingView(
        kind=finding.kind,
        file_path=finding.file_path,
        confidence=finding.confidence,
        export_only=finding.export_only,
        runs_at_load=finding.runs_at_load,
        symbol_name=finding.symbol_name,
        start_line=finding.start_line,
    )


def _new_lines(existing: Iterable[str], reasons: list[str]) -> list[str]:
    seen = set(existing)
    return [line for line in reasons if line not in seen]


__all__ = [
    "WEAK_GUESSED_SHARE",
    "FindingView",
    "GateFacts",
    "apply_deletion_gate",
    "effective_safe_to_delete",
    "weak_resolution_languages",
]
