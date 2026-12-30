"""Unused symbol findings in an unreachable file fold into the file finding.

An ``unreachable_file`` finding already covers the whole file; reporting its
``unused_export`` or ``unused_internal`` symbols alongside it counts one dead
file two or more times. Folding is a presentation step applied by the
reader, not by ``analyze()``, so the stored rows keep every symbol and a read
that filters by kind folds only what it kept. It runs on findings that already
passed ``_settle`` and the ``min_confidence`` filter, so any symbol whose file
finding was dropped stays reported, and it never changes ``safe_to_delete`` or
the file's confidence.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.analysis.dead_code import DeadCodeAnalyzer, DeadCodeKind
from repowise.core.analysis.dead_code.analyzer import fold_unreachable_file_symbols
from repowise.core.analysis.dead_code.models import DeadCodeFindingData
from repowise.core.pipeline.incremental import build_repo_graph
from tests.unit.dead_code._helpers import _build_graph


def _analyze_files(root: Path, files: dict[str, str], config: dict | None = None):
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    _parsed, source_map, builder, _s, _c = build_repo_graph(
        root, [], collect_sources=True, read_only=True
    )
    analyzer = DeadCodeAnalyzer(
        builder.graph(),
        {},
        parsed_files=builder._parsed_files,
        source_map=source_map,
        repo_root=root,
    )
    return analyzer.analyze(config)


def _shown(report):
    """What a reader presents: the analyzer's findings, folded."""
    return fold_unreachable_file_symbols(report.findings)


def test_analyze_keeps_the_symbol_findings_for_the_store() -> None:
    g = _build_graph(
        nodes={
            "pkg/orphan.py": {
                "is_entry_point": False,
                "is_test": False,
                "symbol_count": 1,
                "symbols": [
                    {
                        "name": "lonely_export",
                        "kind": "function",
                        "visibility": "public",
                        "decorators": [],
                        "start_line": 1,
                        "end_line": 3,
                    }
                ],
            },
        },
    )
    report = DeadCodeAnalyzer(g, git_meta_map={}).analyze(
        {"detect_zombie_packages": False, "min_confidence": 0.0}
    )

    assert {(f.kind, f.symbol_name) for f in report.findings} == {
        (DeadCodeKind.UNREACHABLE_FILE, None),
        (DeadCodeKind.UNUSED_EXPORT, "lonely_export"),
    }


def test_unreachable_java_file_folds_its_unused_export(tmp_path: Path) -> None:
    report = _analyze_files(
        tmp_path,
        {
            "src/main/java/com/example/shop/ShopPlugin.java": (
                "package com.example.shop;\n\n"
                "public class ShopPlugin {\n"
                "    public static void main(String[] args) {}\n"
                "}\n"
            ),
            "src/main/java/com/example/shop/events/ShopKeeperDespawnEvent.java": (
                "package com.example.shop.events;\n\npublic class ShopKeeperDespawnEvent {\n}\n"
            ),
        },
    )

    [finding] = _shown(report)
    assert finding.kind is DeadCodeKind.UNREACHABLE_FILE
    assert finding.file_path == (
        "src/main/java/com/example/shop/events/ShopKeeperDespawnEvent.java"
    )
    assert finding.confidence == pytest.approx(0.6)
    assert finding.safe_to_delete is False
    assert any("ShopKeeperDespawnEvent" in line for line in finding.evidence)


def test_unreachable_js_file_folds_its_unused_internals(tmp_path: Path) -> None:
    report = _analyze_files(
        tmp_path,
        {
            "src/orphan.js": (
                "function helperOne() { return 1; }\nfunction helperTwo() { return 2; }\n"
            ),
        },
        config={"detect_zombie_packages": False},
    )

    [finding] = _shown(report)
    assert finding.kind is DeadCodeKind.UNREACHABLE_FILE
    assert finding.file_path == "src/orphan.js"
    assert finding.confidence == pytest.approx(0.6)
    assert finding.safe_to_delete is False
    assert any("helperOne" in line and "helperTwo" in line for line in finding.evidence)


def test_reachable_file_keeps_its_unused_export() -> None:
    g = _build_graph(
        nodes={
            "pkg/main.py": {
                "is_entry_point": True,
                "is_test": False,
                "symbol_count": 0,
                "symbols": [],
            },
            "pkg/utils.py": {
                "is_entry_point": False,
                "is_test": False,
                "symbol_count": 2,
                "symbols": [
                    {
                        "name": "used_fn",
                        "kind": "function",
                        "visibility": "public",
                        "language": "python",
                        "decorators": [],
                        "start_line": 1,
                        "end_line": 2,
                    },
                    {
                        "name": "dead_fn",
                        "kind": "function",
                        "visibility": "public",
                        "language": "python",
                        "decorators": [],
                        "start_line": 4,
                        "end_line": 6,
                    },
                ],
            },
        },
        edges=[
            (
                "pkg/main.py",
                "pkg/utils.py",
                {"edge_type": "imports", "imported_names": ["used_fn"]},
            ),
            (
                "pkg/utils.py::dead_fn",
                "pkg/utils.py::used_fn",
                {"edge_type": "calls", "resolution_origin": "same_file"},
            ),
        ],
    )
    report = DeadCodeAnalyzer(g, git_meta_map={}).analyze({"detect_zombie_packages": False})

    assert [(f.kind, f.symbol_name) for f in report.findings] == [
        (DeadCodeKind.UNUSED_EXPORT, "dead_fn")
    ]
    assert report.findings[0].confidence == pytest.approx(1.0)
    assert report.findings[0].safe_to_delete is True


def test_symbol_survives_when_min_confidence_drops_the_file_finding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    g = _build_graph(
        nodes={
            "pkg/orphan.py": {
                "is_entry_point": False,
                "is_test": False,
                "symbol_count": 1,
                "symbols": [
                    {
                        "name": "lonely_export",
                        "kind": "function",
                        "visibility": "public",
                        "decorators": [],
                        "start_line": 1,
                        "end_line": 3,
                    }
                ],
            },
        },
    )
    analyzer = DeadCodeAnalyzer(g, git_meta_map={})
    orig_settle = analyzer._settle

    def _lower_file(
        findings: list[DeadCodeFindingData], whitelist: list[str]
    ) -> list[DeadCodeFindingData]:
        from dataclasses import replace

        return [
            replace(f, confidence=0.5) if f.kind is DeadCodeKind.UNREACHABLE_FILE else f
            for f in orig_settle(findings, whitelist)
        ]

    monkeypatch.setattr(analyzer, "_settle", _lower_file)
    report = analyzer.analyze({"detect_zombie_packages": False, "min_confidence": 0.6})

    assert [(f.kind, f.symbol_name) for f in _shown(report)] == [
        (DeadCodeKind.UNUSED_EXPORT, "lonely_export")
    ]


def test_symbol_survives_when_settle_drops_the_file_finding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    g = _build_graph(
        nodes={
            "pkg/orphan.py": {
                "is_entry_point": False,
                "is_test": False,
                "symbol_count": 1,
                "symbols": [
                    {
                        "name": "lonely_export",
                        "kind": "function",
                        "visibility": "public",
                        "decorators": [],
                        "start_line": 1,
                        "end_line": 3,
                    }
                ],
            },
        },
    )
    analyzer = DeadCodeAnalyzer(g, git_meta_map={})
    orig_settle = analyzer._settle

    def _drop_file(
        findings: list[DeadCodeFindingData], whitelist: list[str]
    ) -> list[DeadCodeFindingData]:
        return [
            f
            for f in orig_settle(findings, whitelist)
            if f.kind is not DeadCodeKind.UNREACHABLE_FILE
        ]

    monkeypatch.setattr(analyzer, "_settle", _drop_file)
    report = analyzer.analyze({"detect_zombie_packages": False})

    assert [(f.kind, f.symbol_name) for f in _shown(report)] == [
        (DeadCodeKind.UNUSED_EXPORT, "lonely_export")
    ]


def test_hidden_low_confidence_symbol_is_not_folded_into_default_report() -> None:
    g = _build_graph(
        nodes={
            "pkg/orphan.py": {
                "is_entry_point": False,
                "is_test": False,
                "symbol_count": 1,
                "symbols": [
                    {
                        "name": "old_fn_DEPRECATED",
                        "kind": "function",
                        "visibility": "public",
                        "decorators": [],
                        "start_line": 1,
                        "end_line": 3,
                    }
                ],
            },
        },
    )
    report = DeadCodeAnalyzer(g, git_meta_map={}).analyze({"detect_zombie_packages": False})

    assert report.hidden_below_threshold == 1
    shown = _shown(report)
    assert [(f.kind, f.file_path) for f in shown] == [
        (DeadCodeKind.UNREACHABLE_FILE, "pkg/orphan.py")
    ]
    assert not any("old_fn_DEPRECATED" in line for line in shown[0].evidence)


def test_fold_helper_deduplicates_names_and_keeps_unrelated_findings() -> None:
    def _finding(kind: DeadCodeKind, path: str, symbol: str | None = None) -> DeadCodeFindingData:
        return DeadCodeFindingData(
            kind=kind,
            file_path=path,
            symbol_name=symbol,
            symbol_kind="function" if symbol else None,
            confidence=0.5,
            reason="test",
            last_commit_at=None,
            commit_count_90d=0,
            lines=1,
            evidence=["base"],
            safe_to_delete=False,
            primary_owner=None,
            age_days=None,
        )

    file_finding = _finding(DeadCodeKind.UNREACHABLE_FILE, "a.py")
    zombie = _finding(DeadCodeKind.ZOMBIE_PACKAGE, "pkg")
    kept = fold_unreachable_file_symbols(
        [
            file_finding,
            _finding(DeadCodeKind.UNUSED_EXPORT, "a.py", "dup"),
            _finding(DeadCodeKind.UNUSED_INTERNAL, "a.py", "dup"),
            _finding(DeadCodeKind.UNUSED_INTERNAL, "a.py", "_priv"),
            _finding(DeadCodeKind.UNUSED_EXPORT, "b.py", "live_file_export"),
            zombie,
        ]
    )

    assert [f.kind for f in kept] == [
        DeadCodeKind.UNREACHABLE_FILE,
        DeadCodeKind.UNUSED_EXPORT,
        DeadCodeKind.ZOMBIE_PACKAGE,
    ]
    assert file_finding.evidence == ["base", "Declares unused symbols: dup, _priv"]
