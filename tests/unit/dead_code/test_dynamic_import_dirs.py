"""Dynamic-import package clamp: semantics, and the derived set that drives it.

A file beside a dynamic-import file may be loaded at runtime, a weak doubt. That used to be a scan over
``_dynamic_import_files`` run once per candidate, constructing a ``Path`` per
inner iteration: O(candidates x dynamic_files). It is now a precomputed set of
parent directories plus one hash lookup.

These tests pin the clamp's semantics (which package matches, which does not,
and the repo-root case) so the rewrite cannot have moved them.
"""

from __future__ import annotations

import networkx as nx

from repowise.core.analysis.dead_code import DeadCodeAnalyzer, DeadCodeKind
from repowise.core.analysis.dead_code.risk_factors import (
    DOUBT_CONFIDENCE,
    WEAK_DOUBT_CONFIDENCE,
    Doubt,
)

from ._helpers import _build_graph

_DETECT_UNREACHABLE_ONLY = {
    "detect_unused_exports": False,
    "detect_unused_internals": False,
    "detect_zombie_packages": False,
    "min_confidence": 0.0,
}


def _orphan_graph() -> nx.DiGraph:
    """Two packages, one carrying a dynamic edge and one not."""
    return _build_graph(
        nodes={
            # pkg_a: orphan sits in the SAME package as a dynamic edge target
            "pkg_a/orphan.py": {"symbol_count": 5, "symbols": []},
            "pkg_a/dispatcher.py": {"symbol_count": 3, "symbols": []},
            "pkg_a/handler.py": {"is_entry_point": True, "symbol_count": 3, "symbols": []},
            # pkg_b: orphan sits in a package with NO dynamic edge at all
            "pkg_b/orphan.py": {"symbol_count": 5, "symbols": []},
        },
        edges=[("pkg_a/dispatcher.py", "pkg_a/handler.py", {"edge_type": "dynamic_uses"})],
    )


_DYNAMIC_LINE = "Package uses dynamic imports or runtime-resolved edges"


def _doubted(finding) -> bool:
    return _DYNAMIC_LINE in finding.evidence


def _unreachable(report, path: str):
    hits = [
        f for f in report.findings if f.file_path == path and f.kind == DeadCodeKind.UNREACHABLE_FILE
    ]
    assert len(hits) == 1, f"expected exactly one unreachable finding for {path}, got {hits}"
    return hits[0]


def test_same_package_dynamic_import_clamps_confidence():
    """An orphan beside a dynamically-reached file stays a review candidate."""
    analyzer = DeadCodeAnalyzer(_orphan_graph())
    report = analyzer.analyze(dict(_DETECT_UNREACHABLE_ONLY))

    finding = _unreachable(report, "pkg_a/orphan.py")
    assert _doubted(finding)
    assert finding.confidence <= DOUBT_CONFIDENCE[Doubt.RUNTIME_FOLDER] == WEAK_DOUBT_CONFIDENCE
    assert not finding.safe_to_delete


def test_other_package_is_not_clamped():
    """The discriminating case: the clamp is per-package, not repo-wide.

    A membership test that dropped the directory would clamp every orphan in
    the repo as soon as one dynamic import existed anywhere.
    """
    analyzer = DeadCodeAnalyzer(_orphan_graph())
    report = analyzer.analyze(dict(_DETECT_UNREACHABLE_ONLY))

    finding = _unreachable(report, "pkg_b/orphan.py")
    assert not _doubted(finding)


def test_dynamic_import_dirs_holds_packages_not_files():
    """The lookup key is the parent directory, and only for packages that have one."""
    analyzer = DeadCodeAnalyzer(_orphan_graph(), git_meta_map={})

    assert analyzer._dynamic_import_dirs == {"pkg_a"}


def test_repo_root_dynamic_import_clamps_other_root_files():
    """A dynamic import at the repo root clamps every other root-level orphan.

    ``Path("main.py").parent`` is ``.``, so the root behaves as one package and
    a single root-level dynamic import caps confidence for all its neighbours.
    Surprising enough to pin: it is the case a future rewrite is most likely to
    get wrong, and bare filenames are real node ids in this codebase.
    """
    graph = _build_graph(
        nodes={
            "loader.py": {"symbol_count": 3, "symbols": []},
            "main.py": {"is_entry_point": True, "symbol_count": 3, "symbols": []},
            "orphan.py": {"symbol_count": 5, "symbols": []},
            "pkg_c/orphan.py": {"symbol_count": 5, "symbols": []},
        },
        edges=[("loader.py", "main.py", {"edge_type": "dynamic_uses"})],
    )
    analyzer = DeadCodeAnalyzer(graph)
    assert analyzer._dynamic_import_dirs == {"."}

    report = analyzer.analyze(dict(_DETECT_UNREACHABLE_ONLY))

    # Root-level neighbour of the dynamic import: clamped.
    assert _doubted(_unreachable(report, "orphan.py"))
    # A real subpackage is unaffected by the root's dynamic import.
    assert not _doubted(_unreachable(report, "pkg_c/orphan.py"))


def test_clamp_reads_the_derived_set_not_the_file_set():
    """The precomputed directory set is what the clamp consults.

    Pins the derived-state contract documented on ``_dynamic_import_dirs``:
    widening ``_dynamic_import_files`` alone must not move a verdict, because
    the lookup no longer walks that collection. This is what fails if the
    per-candidate scan is ever reintroduced.
    """
    graph = _orphan_graph()

    analyzer = DeadCodeAnalyzer(graph)
    # A dynamic-import file in pkg_b, registered ONLY in the file set.
    analyzer._dynamic_import_files = analyzer._dynamic_import_files | {"pkg_b/late.py"}

    report = analyzer.analyze(dict(_DETECT_UNREACHABLE_ONLY))

    assert not _doubted(_unreachable(report, "pkg_b/orphan.py"))


def test_an_unused_export_gives_the_dynamic_import_reason_only_beside_one():
    """A risky path is the same doubt about an export, without any dynamic import near it."""
    symbol = {"name": "unused_thing", "kind": "function", "visibility": "public"}
    graph = _build_graph(
        nodes={
            "pkg_a/dispatcher.py": {"symbol_count": 1, "symbols": []},
            "pkg_a/handler.py": {"symbol_count": 1, "symbols": []},
            "pkg_a/other.py": {"symbol_count": 1, "symbols": [dict(symbol)]},
            "scripts/helper.py": {"symbol_count": 1, "symbols": [dict(symbol)]},
            "app.py": {"is_entry_point": True, "symbol_count": 1, "symbols": []},
        },
        edges=[
            ("pkg_a/dispatcher.py", "pkg_a/handler.py", {"edge_type": "dynamic_uses"}),
            ("app.py", "pkg_a/other.py", {"edge_type": "imports", "imported_names": ["x"]}),
            ("app.py", "scripts/helper.py", {"edge_type": "imports", "imported_names": ["x"]}),
        ],
    )
    report = DeadCodeAnalyzer(graph, git_meta_map={}).analyze(
        {"detect_unreachable_files": False, "detect_zombie_packages": False, "min_confidence": 0.0}
    )
    said = {
        f.file_path: any(line.startswith(_DYNAMIC_LINE) for line in f.evidence)
        for f in report.findings
        if f.kind == DeadCodeKind.UNUSED_EXPORT
    }
    assert said == {"pkg_a/other.py": True, "scripts/helper.py": False}
