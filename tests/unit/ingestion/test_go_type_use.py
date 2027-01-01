"""Go Phase 3 — call & type-reference resolution.

Covers the full chain that turns Go's package semantics into graph edges
the dead-code analyzer can read:

* ``@param.type`` capture → ``TypeReference`` extraction with the Go head
  extractor (unwraps ``*T`` / ``[]T`` / ``map[K]V`` / ``pkg.T``);
* ``_resolve_go_type_refs`` → ``type_use`` edges for types used only as
  field / parameter / return / composite-literal types;
* package-aware call resolution (``pkg.Func`` across a multi-file package,
  and bare same-package sibling calls);
* the end-to-end dead-code outcome: types/functions used cross-file or
  cross-package are no longer flagged, while genuinely-dead symbols still
  are (the honesty guard).

All tests drive the real parser, GraphBuilder and analyzer — no mocking of
the resolution path.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import ClassVar

import networkx as nx
import pytest

from repowise.core.analysis.dead_code import DeadCodeAnalyzer, DeadCodeKind
from repowise.core.ingestion.graph import GraphBuilder
from repowise.core.ingestion.models import FileInfo
from repowise.core.ingestion.parser import ASTParser

_PARSER = ASTParser()


def _file_info(path: str, abs_path: str) -> FileInfo:
    return FileInfo(
        path=path,
        abs_path=abs_path,
        language="go",
        size_bytes=100,
        git_hash="",
        last_modified=datetime.now(),
        is_test=path.endswith("_test.go"),
        is_config=False,
        is_api_contract=False,
        is_entry_point=False,
    )


# --- A small multi-package module written to disk, mirroring Hugo's -------
# cache/dynacache layout (multi-file package + cross-package consumer).

_MODULE = "example.com/app"

_SOURCES: dict[str, str] = {
    "go.mod": "module example.com/app\n\ngo 1.22\n",
    # --- dynacache: a multi-file package ---
    "cache/dynacache/dynacache.go": (
        "package dynacache\n\n"
        "// Cache is used cross-package as a return type.\n"
        "type Cache struct {\n"
        "\tpart *Partition\n"
        "}\n\n"
        "// Partition is referenced from options.go (cross-file) and here.\n"
        "type Partition struct{}\n\n"
        "func (c *Cache) Part() *Partition { return c.part }\n\n"
        "// newPartition is private and called from the sibling options.go.\n"
        "func newPartition() *Partition { return &Partition{} }\n\n"
        "// orphanInternal is private and never called — genuinely dead.\n"
        "func orphanInternal() {}\n"
    ),
    "cache/dynacache/options.go": (
        "package dynacache\n\n"
        "// Options is used cross-package as a composite literal.\n"
        "type Options struct {\n"
        "\tseed *Partition\n"
        "}\n\n"
        "// New is exported and called cross-package from consumer.\n"
        "func New(o Options) *Cache {\n"
        "\t_ = newPartition()\n"
        "\treturn &Cache{}\n"
        "}\n"
    ),
    # --- consumer: imports dynacache, uses it only via types + a call ---
    "consumer/consumer.go": (
        "package consumer\n\n"
        'import "example.com/app/cache/dynacache"\n\n'
        "// Build references New (call), Options (composite) and Cache\n"
        "// (return type) across the package boundary.\n"
        "func Build() *dynacache.Cache {\n"
        "\treturn dynacache.New(dynacache.Options{})\n"
        "}\n\n"
        "// DeadExport is exported and never referenced — genuinely dead.\n"
        "func DeadExport() {}\n"
    ),
    # --- main: the entry that reaches consumer.Build ---
    "cmd/app/main.go": (
        "package main\n\n"
        'import "example.com/app/consumer"\n\n'
        "func main() { consumer.Build() }\n"
    ),
}


def _build_graph(repo: Path) -> nx.DiGraph:
    """Write the module to *repo*, parse every .go file, build the graph."""
    for rel, body in _SOURCES.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")

    builder = GraphBuilder(repo_path=repo)
    for rel in _SOURCES:
        if not rel.endswith(".go"):
            continue
        abs_path = str((repo / rel).resolve())
        parsed = _PARSER.parse_file(_file_info(rel, abs_path), (repo / rel).read_bytes())
        builder.add_file(parsed)
    return builder.build()


# ---------------------------------------------------------------------------
# Parser: Go type-ref extraction + head unwrapping
# ---------------------------------------------------------------------------


class TestGoTypeRefExtraction:
    def _parse(self, body: str) -> list:
        info = _file_info("p/f.go", "/repo/p/f.go")
        return _PARSER.parse_file(info, body.encode("utf-8")).type_refs

    def test_field_param_return_composite_captured(self) -> None:
        refs = self._parse(
            "package p\n"
            "type Opt struct { inner *Bar }\n"
            "func New(o Opt) *Baz { return &Baz{} }\n"
        )
        names = {r.type_name for r in refs}
        assert {"Bar", "Opt", "Baz"} <= names

    def test_builtins_filtered(self) -> None:
        refs = self._parse(
            "package p\n"
            "func f(s string, n int, b bool, e error) (float64, byte) { return 0, 0 }\n"
        )
        names = {r.type_name for r in refs}
        assert names.isdisjoint({"string", "int", "bool", "error", "float64", "byte"})

    def test_qualifier_dropped_and_containers_unwrapped(self) -> None:
        refs = self._parse(
            "package p\n"
            "type T struct {\n"
            "\ta *Alpha\n"
            "\tb []Beta\n"
            "\tc map[string]Gamma\n"
            "\td pkg.Delta\n"
            "}\n"
        )
        names = {r.type_name for r in refs}
        # Pointer/slice/map unwrapped to their named element; map key (string)
        # filtered; qualifier on pkg.Delta kept beside the bare type.
        assert {"Alpha", "Beta", "Gamma", "Delta"} <= names
        assert "pkg" not in names
        assert "string" not in names
        assert {r.type_name: r.qualifier for r in refs}["Delta"] == "pkg"
        assert {r.type_name: r.qualifier for r in refs}["Alpha"] is None

    def test_single_uppercase_generic_param_skipped(self) -> None:
        refs = self._parse("package p\nfunc f[T any](x T) T { return x }\n")
        assert "T" not in {r.type_name for r in refs}


# ---------------------------------------------------------------------------
# type_use edges + call edges (end-to-end through GraphBuilder)
# ---------------------------------------------------------------------------


class TestGoTypeUseEdges:
    def test_cross_package_type_use_edges(self, tmp_path: Path) -> None:
        graph = _build_graph(tmp_path)
        consumer = "consumer/consumer.go"
        # Cache lives in dynacache.go, Options in options.go — both reached
        # from consumer only as types, never imported by name.
        assert graph.has_edge(consumer, "cache/dynacache/dynacache.go")
        assert graph.has_edge(consumer, "cache/dynacache/options.go")
        cache_edge = graph[consumer]["cache/dynacache/dynacache.go"]
        opt_edge = graph[consumer]["cache/dynacache/options.go"]
        assert "Cache" in cache_edge.get("imported_names", [])
        assert "Options" in opt_edge.get("imported_names", [])

    def test_same_package_cross_file_type_use_edge(self, tmp_path: Path) -> None:
        graph = _build_graph(tmp_path)
        # options.go references Partition (defined in dynacache.go) as a field.
        edge = graph.get_edge_data(
            "cache/dynacache/options.go", "cache/dynacache/dynacache.go", {}
        )
        assert "Partition" in edge.get("imported_names", [])


class TestGoQualifiedTypes:
    """The package a type is written with decides where it is looked up."""

    _FILES: ClassVar[dict[str, str]] = {
        "go.mod": "module example.com/app\n\ngo 1.22\n",
        "shop/buffer.go": "package shop\n\ntype Buffer struct{}\n",
        "store/buffer.go": "package store\n\ntype Buffer struct{}\n\ntype Crate struct{}\n",
        # The package's name is not the end of its path.
        "go-cart/cart.go": "package cart\n\ntype Buffer struct{}\n",
    }

    def _links(
        self,
        repo: Path,
        source: str,
        name: str = "Buffer",
        path: str = "shop/use.go",
        **more: str,
    ) -> set[str]:
        """The files that *path* is linked to by the type *name*."""
        files = {**self._FILES, **more, path: source}
        builder = GraphBuilder(repo_path=repo)
        for rel, body in files.items():
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_text(body, encoding="utf-8")
        for rel in files:
            if rel.endswith(".go"):
                info = _file_info(rel, str((repo / rel).resolve()))
                builder.add_file(_PARSER.parse_file(info, (repo / rel).read_bytes()))
        graph = builder.build()
        return {
            target
            for _, target, data in graph.out_edges(path, data=True)
            if name in data.get("imported_names", [])
        }

    @pytest.mark.parametrize(
        ("imported", "written", "expected"),
        [
            ('"bytes"', "*bytes.Buffer", set()),
            ('"bytes"', "[]*bytes.Buffer", set()),
            ('"bytes"', "map[string]bytes.Buffer", set()),
            ('"bytes"', "*Buffer", {"shop/buffer.go"}),
            ('"example.com/app/store"', "*store.Buffer", {"store/buffer.go"}),
            ('st "example.com/app/store"', "*st.Buffer", {"store/buffer.go"}),
            ('"example.com/app/go-cart"', "*cart.Buffer", {"go-cart/cart.go"}),
            ('"example.com/app/store"', "*Buffer", {"shop/buffer.go"}),
        ],
    )
    def test_the_qualifier_picks_the_package(
        self, tmp_path: Path, imported: str, written: str, expected: set[str]
    ) -> None:
        source = f"package shop\n\nimport {imported}\n\nfunc use(b {written}) {{}}\n"
        assert self._links(tmp_path, source) == expected

    def test_both_forms_in_one_file_link_to_both(self, tmp_path: Path) -> None:
        source = (
            'package shop\n\nimport "example.com/app/store"\n\n'
            "func use(a *Buffer, b *store.Buffer) {}\n"
        )
        assert self._links(tmp_path, source) == {"shop/buffer.go", "store/buffer.go"}

    def test_a_dot_import_is_written_bare(self, tmp_path: Path) -> None:
        source = 'package shop\n\nimport . "example.com/app/store"\n\nfunc use(c *Crate) {}\n'
        assert self._links(tmp_path, source, "Crate") == {"store/buffer.go"}


    def test_a_test_or_ignored_file_does_not_name_the_package(self, tmp_path: Path) -> None:
        more = {
            "go-cart/api_test.go": "package cart_test\n",
            "go-cart/a_gen.go": "//go:build ignore\n\npackage main\n\nfunc main() {}\n",
        }
        source = 'package shop\n\nimport "example.com/app/go-cart"\n\nfunc use(b cart.Buffer) {}\n'
        assert self._links(tmp_path, source, **more) == {"go-cart/cart.go"}

    def test_an_external_test_sees_what_the_packages_tests_export(self, tmp_path: Path) -> None:
        more = {"store/export_test.go": "package store\n\ntype Shown = Crate\n"}
        source = (
            'package store_test\n\nimport "example.com/app/store"\n\n'
            "func check(a *store.Shown, b *store.Crate) {}\n"
        )
        where = "store/store_test.go"
        assert self._links(tmp_path, source, "Shown", where, **more) == {"store/export_test.go"}
        assert self._links(tmp_path, source, "Crate", where, **more) == {"store/buffer.go"}

    @pytest.mark.parametrize(("dot", "written"), [(". ", "*Buffer"), ("", "*store.Buffer")])
    def test_an_external_test_finds_its_package_by_an_unknown_path(
        self, tmp_path: Path, dot: str, written: str
    ) -> None:
        source = f'package store_test\n\nimport {dot}"lib/store"\n\nfunc check(b {written}) {{}}\n'
        found = self._links(tmp_path, source, path="store/store_test.go")
        assert found == {"store/buffer.go"}

    def test_an_alias_hides_the_packages_own_name(self, tmp_path: Path) -> None:
        more = {"zlib/v2/decoder.go": "package json\n\ntype Buffer struct{}\n"}
        source = (
            'package shop\n\nimport (\n\t"encoding/json"\n\tv2 "example.com/app/zlib/v2"\n)\n\n'
            "func use(a *json.Buffer, b v2.Options) {}\n"
        )
        assert self._links(tmp_path, source, **more) == set()

    def test_a_replaced_module_keeps_its_packages_name(self, tmp_path: Path) -> None:
        more = {
            "go.mod": (
                "module example.com/app\n\ngo 1.22\n\n"
                "replace example.com/legacy/go-client => ./libs/client\n"
            ),
            "libs/client/go.mod": "module example.com/go-client\n\ngo 1.22\n",
            "libs/client/client.go": "package client\n\ntype Buffer struct{}\n",
        }
        source = 'package shop\n\nimport "example.com/go-client"\n\nfunc use(b client.Buffer) {}\n'
        assert self._links(tmp_path, source, **more) == {"libs/client/client.go"}


class TestGoCallResolution:
    def test_package_qualified_call_resolves_across_files(self, tmp_path: Path) -> None:
        graph = _build_graph(tmp_path)
        # consumer.Build calls dynacache.New; New is defined in options.go,
        # not the package's first file. The package-aware resolver must
        # still produce the calls edge.
        build_id = "consumer/consumer.go::Build"
        new_id = "cache/dynacache/options.go::New"
        assert graph.has_edge(build_id, new_id)
        assert graph[build_id][new_id]["edge_type"] == "calls"

    def test_same_package_bare_call_resolves(self, tmp_path: Path) -> None:
        graph = _build_graph(tmp_path)
        # New (options.go) calls newPartition (dynacache.go) with no import.
        caller = "cache/dynacache/options.go::New"
        callee = "cache/dynacache/dynacache.go::newPartition"
        assert graph.has_edge(caller, callee)
        assert graph[caller][callee]["edge_type"] == "calls"


# ---------------------------------------------------------------------------
# Dead-code outcome — the honesty guard
# ---------------------------------------------------------------------------


class TestGoSameFileTypeUseFallback:
    """Regression coverage for the same-file fallback in
    ``_resolve_go_type_refs`` (see commit "fix(go): rescue same-file type
    references from unused_export false positives").

    A single-file Go package with no imports has an empty candidate set —
    ``own_pkg.files`` is just ``{from_path}``, discarded before the loop.
    Before the fix, ``if not candidates: return 0`` bailed out of the whole
    function for such files, so a type used only within that one file (as a
    field/return type, never imported anywhere) was never stamped onto
    ``local_type_uses`` and read as a genuinely-dead export. This is exactly
    the shape of the 7 false positives the fix rescues.
    """

    _SOURCES: ClassVar[dict[str, str]] = {
        "go.mod": "module example.com/widget\n\ngo 1.22\n",
        # Single-file package, zero imports — candidates is empty for this
        # file even before ``from_path`` is discarded.
        "widget/widget.go": (
            "package widget\n\n"
            "// Widget is exported and used only as a return type within\n"
            "// this same file — no cross-file or cross-package reference.\n"
            "type Widget struct{}\n\n"
            "func NewWidget() *Widget { return &Widget{} }\n\n"
            "// DeadWidget is exported and never referenced anywhere — a true\n"
            "// positive that must survive the same-file rescue.\n"
            "type DeadWidget struct{}\n"
        ),
    }

    def _build_graph(self, repo: Path) -> nx.DiGraph:
        for rel, body in self._SOURCES.items():
            p = repo / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body, encoding="utf-8")

        builder = GraphBuilder(repo_path=repo)
        for rel in self._SOURCES:
            if not rel.endswith(".go"):
                continue
            abs_path = str((repo / rel).resolve())
            parsed = _PARSER.parse_file(_file_info(rel, abs_path), (repo / rel).read_bytes())
            builder.add_file(parsed)
        return builder.build()

    def test_same_file_return_type_stamped_as_local_type_use(self, tmp_path: Path) -> None:
        graph = self._build_graph(tmp_path)
        node_data = graph.nodes["widget/widget.go"]
        assert "Widget" in node_data.get("local_type_uses", set())

    def test_same_file_only_type_not_flagged_unused_export(self, tmp_path: Path) -> None:
        graph = self._build_graph(tmp_path)
        analyzer = DeadCodeAnalyzer(graph, git_meta_map={})
        report = analyzer.analyze(
            {
                "detect_unreachable_files": False,
                "detect_zombie_packages": False,
                "detect_unused_internals": True,
                "min_confidence": 0.0,
            }
        )
        unused_exports = {
            f.symbol_name for f in report.findings if f.kind == DeadCodeKind.UNUSED_EXPORT
        }
        assert "Widget" not in unused_exports

    def test_single_file_dead_export_still_flagged(self, tmp_path: Path) -> None:
        # True-positive guard: the same-file rescue must not turn into a
        # blanket "never flag single-file exports." DeadWidget lives in the
        # same single-file, no-import package that hits the rescue path, but
        # is never referenced — it must still be flagged unused_export.
        graph = self._build_graph(tmp_path)
        analyzer = DeadCodeAnalyzer(graph, git_meta_map={})
        report = analyzer.analyze(
            {
                "detect_unreachable_files": False,
                "detect_zombie_packages": False,
                "detect_unused_internals": True,
                "min_confidence": 0.0,
            }
        )
        unused_exports = {
            f.symbol_name for f in report.findings if f.kind == DeadCodeKind.UNUSED_EXPORT
        }
        assert "DeadWidget" in unused_exports


class TestGoDeadCodeOutcome:
    def _report(self, graph: nx.DiGraph):
        analyzer = DeadCodeAnalyzer(graph, git_meta_map={})
        return analyzer.analyze(
            {
                "detect_unreachable_files": False,
                "detect_zombie_packages": False,
                "detect_unused_internals": True,
                "min_confidence": 0.0,
            }
        )

    def test_used_types_and_functions_not_flagged(self, tmp_path: Path) -> None:
        report = self._report(_build_graph(tmp_path))
        unused_exports = {
            f.symbol_name for f in report.findings if f.kind == DeadCodeKind.UNUSED_EXPORT
        }
        # Cross-package / cross-file uses must clear these.
        assert {"New", "Cache", "Options", "Partition", "Build"}.isdisjoint(unused_exports)

    def test_genuinely_dead_export_still_flagged(self, tmp_path: Path) -> None:
        report = self._report(_build_graph(tmp_path))
        unused_exports = {
            f.symbol_name for f in report.findings if f.kind == DeadCodeKind.UNUSED_EXPORT
        }
        assert "DeadExport" in unused_exports

    def test_private_called_across_siblings_not_flagged(self, tmp_path: Path) -> None:
        report = self._report(_build_graph(tmp_path))
        unused_internals = {
            f.symbol_name for f in report.findings if f.kind == DeadCodeKind.UNUSED_INTERNAL
        }
        # newPartition is called from a sibling file → live now that the Go
        # exemption is lifted and same-package call edges exist.
        assert "newPartition" not in unused_internals

    def test_genuinely_dead_internal_still_flagged(self, tmp_path: Path) -> None:
        report = self._report(_build_graph(tmp_path))
        unused_internals = {
            f.symbol_name for f in report.findings if f.kind == DeadCodeKind.UNUSED_INTERNAL
        }
        assert "orphanInternal" in unused_internals
