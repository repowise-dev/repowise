"""The one rule that decides whether a finding is safe to delete or for review.

Confidence ranks a finding; "safe to delete" is a promise that removing it
breaks nothing, so every condition here is needed. The gate only withholds: it
never raises confidence, never changes a tier, and never turns
``safe_to_delete`` on.

- :func:`apply_deletion_gate` runs once at the end of an analysis, with the
  graph and repository root in hand, and writes an evidence line for each
  reason it withholds a finding.
- :func:`deletion_verdict` answers for a finding or stored row: safe, or the
  plain reasons it is for review. It re-checks what the columns show, so a row
  written before a reason existed is held to it. Reasons that need the graph
  cannot fire there; the stored flag and evidence already carry them.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NamedTuple

from ...code_origin import code_origin, path_origin
from ...ingestion.symbol_identity import file_of_symbol
from ..health.rows import field as read
from .constants import _WEAK_RESOLVER_LANGUAGES
from .models import _LINES_UNKNOWN
from .ran_veto import RAN_LINE_PREFIX
from .risk_factors import (
    DELETABLE_KINDS,
    REVIEW_ONLY_REASONS,
    SAFE_CONFIDENCE_THRESHOLD,
    path_risk_factors,
    risk_evidence,
)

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

    @classmethod
    def from_graph(
        cls,
        graph: Any,
        ready: list[Any],
        repo_root: Any | None = None,
        open_calls: OpenCalls | None = None,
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
        )


Blocker = Callable[[FindingView, GateFacts], str | None]


def _kind_reason(view: FindingView, _facts: GateFacts) -> str | None:
    if view.kind in DELETABLE_KINDS:
        return None
    return REVIEW_ONLY_REASONS.get(view.kind or "", "This kind of finding is not proven by imports")


def _path_reason(view: FindingView, _facts: GateFacts) -> str | None:
    return risk_evidence(path_risk_factors(view.file_path))


def _confidence_reason(view: FindingView, _facts: GateFacts) -> str | None:
    if view.confidence >= SAFE_CONFIDENCE_THRESHOLD:
        return None
    return f"Confidence {view.confidence:.2f} is below {SAFE_CONFIDENCE_THRESHOLD:.2f}"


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
        "line range, so it is not safe to delete"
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


#: Every condition a finding has to pass, in evidence order. Confidence comes
#: last: it says that something speaks against the finding, not what.
_BLOCKERS: tuple[Blocker, ...] = (
    _kind_reason,
    _path_reason,
    _docs_example_reason,
    _export_only_reason,
    _load_time_reason,
    _convention_load_reason,
    _weak_language_reason,
    _open_call_reason,
    _confidence_reason,
)


def _blockers(view: FindingView, facts: GateFacts) -> list[str]:
    return [line for check in _BLOCKERS if (line := check(view, facts))]


class DeletionVerdict(NamedTuple):
    """Safe to delete, or for review and why, the most specific reason first."""

    safe: bool
    reasons: tuple[str, ...] = ()


def deletion_verdict(finding: Any) -> DeletionVerdict:
    """The verdict on a finding in any shape: analyzer data, stored row, served row, mapping."""
    if is_safe(finding):
        return DeletionVerdict(True)
    reasons = [*_recorded_doubts(finding), *_column_blockers(finding)]
    return DeletionVerdict(False, tuple(dict.fromkeys(reasons)) or (_UNRECORDED,))


def is_safe(finding: Any) -> bool:
    """Whether a finding in any shape is safe to delete.

    Monotonic: never True when its own flag is False.
    """
    return bool(read(finding, "safe_to_delete")) and not _column_blockers(finding)


def effective_safe_to_delete(
    confidence: float,
    file_path: str,
    stored_safe: bool,
    kind: str | None,
) -> bool:
    """:func:`is_safe` for a caller that holds the columns and no row."""
    return is_safe(
        {
            "confidence": confidence,
            "file_path": file_path,
            "safe_to_delete": stored_safe,
            "kind": kind,
        }
    )


#: The reason for a row stored as not safe with nothing that says why.
_UNRECORDED = "A check for a safe deletion did not pass"


def _column_blockers(finding: Any) -> list[str]:
    view = FindingView(
        kind=read(finding, "kind"),
        file_path=read(finding, "file_path") or "",
        confidence=float(read(finding, "confidence") or 0.0),
    )
    return _blockers(view, GateFacts())


def _recorded_doubts(finding: Any) -> list[str]:
    """What the finding itself carries against a deletion: a run that saw it, another
    repository that may use it, and the doubts its analysis raised."""
    lines = [line for line in _evidence(finding) if line != _LINES_UNKNOWN]
    ran = [line for line in lines if line.startswith(RAN_LINE_PREFIX)]
    note = read(finding, "cross_repo_note")
    # Of the other kinds, some say in several lines why they were flagged.
    flagged_once = read(finding, "kind") in (*DELETABLE_KINDS, "unreachable_file")
    doubts = [line for line in lines[1:] if line not in ran] if flagged_once else []
    return [*ran, *([note] if note else []), *doubts]


def _evidence(finding: Any) -> list[str]:
    lines = read(finding, "evidence")
    if lines is None:
        try:
            lines = json.loads(read(finding, "evidence_json") or "[]")
        except (TypeError, ValueError):
            return []
    if not isinstance(lines, list):
        return []
    # An index from an older version holds the earlier words.
    return [
        line.replace("not deletion-ready", "not safe to delete")
        for line in lines
        if isinstance(line, str)
    ]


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
) -> list[Any]:
    """Withhold ``safe_to_delete`` from every finding a reason blocks.

    Each withheld finding gets the reasons as evidence lines. The repository
    facts are built only when some finding is still deletion-ready. Mutates
    in place and returns the same list.
    """
    ready = [f for f in findings if f.safe_to_delete]
    if not ready:
        return findings
    facts = GateFacts.from_graph(graph, ready, repo_root, open_calls)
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
    "DeletionVerdict",
    "FindingView",
    "GateFacts",
    "apply_deletion_gate",
    "deletion_verdict",
    "effective_safe_to_delete",
    "is_safe",
    "weak_resolution_languages",
]
