"""C/C++ forward declaration ↔ definition pairing in call resolution (#1601).

The standard C++ layout declares a function in a header and defines it in a
.cpp. Both land as same-named symbols, and every resolution tier below the
same-file one looks names up in the *header's* symbol table, because the
header is what a caller includes. The call edge therefore attached to the
declaration and the definition was left with no inbound edge at all, which
read as a ``safe_to_delete`` unused export.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder


def _build(repo: Path):
    traverser = FileTraverser(repo)
    parser = ASTParser()
    builder = GraphBuilder(repo_path=repo)
    for fi in traverser.traverse():
        builder.add_file(parser.parse_file(fi, Path(fi.abs_path).read_bytes()))
    return builder.build()


def _callers_of(graph, symbol_id: str) -> set[str]:
    return {
        pred
        for pred in graph.predecessors(symbol_id)
        if graph[pred][symbol_id].get("edge_type") == "calls"
    }


class TestDeclarationFlag:
    def test_header_declaration_is_marked(self, tmp_path: Path) -> None:
        (tmp_path / "shapes.h").write_text("namespace Geo { double Area(double r); }\n")
        graph = _build(tmp_path)
        assert graph.nodes["shapes.h::Area"]["is_declaration"] is True

    def test_definition_is_not_marked(self, tmp_path: Path) -> None:
        (tmp_path / "shapes.cpp").write_text(
            "namespace Geo { double Area(double r) { return r; } }\n"
        )
        graph = _build(tmp_path)
        assert graph.nodes["shapes.cpp::Area"]["is_declaration"] is False

    def test_non_cpp_language_never_marked(self, tmp_path: Path) -> None:
        # ``declaration_node_types`` is empty for every other language, so the
        # flag stays off and the redirect below is a C/C++-only behaviour.
        (tmp_path / "mod.py").write_text("def area(r):\n    return r\n")
        graph = _build(tmp_path)
        assert graph.nodes["mod.py::area"]["is_declaration"] is False


class TestCallAttachesToDefinition:
    def test_cross_file_call_reaches_the_definition(self, tmp_path: Path) -> None:
        (tmp_path / "shapes.h").write_text("namespace Geo { double Area(double r); }\n")
        (tmp_path / "shapes.cpp").write_text(
            '#include "shapes.h"\n'
            "namespace Geo { double Area(double r) { return 3.14 * r * r; } }\n"
        )
        (tmp_path / "main.cpp").write_text(
            '#include "shapes.h"\nint main() { return (int)Geo::Area(2.0); }\n'
        )
        graph = _build(tmp_path)
        assert _callers_of(graph, "shapes.cpp::Area") == {"main.cpp::main"}
        # The declaration keeps its ``defines`` edge and nothing else.
        assert _callers_of(graph, "shapes.h::Area") == set()

    def test_c_translation_unit_pairing(self, tmp_path: Path) -> None:
        (tmp_path / "util.h").write_text("int helper(void);\n")
        (tmp_path / "util.c").write_text('#include "util.h"\nint helper(void) { return 1; }\n')
        (tmp_path / "app.c").write_text('#include "util.h"\nint run(void) { return helper(); }\n')
        graph = _build(tmp_path)
        assert _callers_of(graph, "util.c::helper") == {"app.c::run"}

    def test_same_file_forward_declaration(self, tmp_path: Path) -> None:
        # A .cpp that forward-declares a helper above its own body holds both
        # records; the declaration must not shadow the definition in the
        # file-level symbol index.
        (tmp_path / "solo.cpp").write_text(
            "static int helper(int);\n"
            "int run() { return helper(1); }\n"
            "static int helper(int v) { return v * 2; }\n"
        )
        graph = _build(tmp_path)
        assert "solo.cpp::run" in _callers_of(graph, "solo.cpp::helper")

    def test_paired_declaration_records_its_definition(self, tmp_path: Path) -> None:
        (tmp_path / "shapes.h").write_text("double Area(double r);\n")
        (tmp_path / "shapes.cpp").write_text(
            '#include "shapes.h"\ndouble Area(double r) { return r; }\n'
        )
        graph = _build(tmp_path)
        assert graph.nodes["shapes.h::Area"]["defined_by"] == "shapes.cpp::Area"

    def test_orphaned_prototype_records_no_definition(self, tmp_path: Path) -> None:
        (tmp_path / "orphan.h").write_text("double Vanished(double r);\n")
        graph = _build(tmp_path)
        assert graph.nodes["orphan.h::Vanished"].get("defined_by") is None

    def test_a_function_of_another_language_is_no_definition(self, tmp_path: Path) -> None:
        (tmp_path / "api.h").write_text("int start(int x);\n")
        (tmp_path / "a.py").write_text("def start(x):\n    return x\n")
        (tmp_path / "m.cpp").write_text('#include "api.h"\nint run() { return start(1); }\n')
        graph = _build(tmp_path)
        assert graph.nodes["api.h::start"].get("defined_by") is None
        assert not _callers_of(graph, "a.py::start")
        assert _callers_of(graph, "api.h::start") == {"m.cpp::run"}

    def test_overload_set_across_files_is_left_alone(self, tmp_path: Path) -> None:
        # Two definitions of ``Area`` in different translation units, neither
        # including the header: the pairing is genuinely ambiguous, so no
        # redirect is invented.
        (tmp_path / "shapes.h").write_text("double Area(double r);\n")
        (tmp_path / "circle.cpp").write_text("double Area(double r) { return r; }\n")
        (tmp_path / "square.cpp").write_text("double Area(double r) { return r * r; }\n")
        graph = _build(tmp_path)
        assert _callers_of(graph, "circle.cpp::Area") == set()
        assert _callers_of(graph, "square.cpp::Area") == set()

    def test_definition_with_the_declared_parameters_is_chosen(self, tmp_path: Path) -> None:
        # The body sits in an ``-inl.h`` that reaches the header through
        # another, while a file including it directly defines an ``emit`` of
        # other parameters, as a sibling namespace may.
        (tmp_path / "base.h").write_text("void emit(const char* s);\n")
        (tmp_path / "format.h").write_text('#include "base.h"\n')
        (tmp_path / "format-inl.h").write_text(
            '#include "format.h"\nvoid emit(const char* s) { }\n'
        )
        (tmp_path / "color.h").write_text('#include "base.h"\nvoid emit(int style) { }\n')
        (tmp_path / "use.cpp").write_text('#include "base.h"\nvoid run() { emit("x"); }\n')
        graph = _build(tmp_path)
        assert _callers_of(graph, "format-inl.h::emit") == {"use.cpp::run"}
        assert _callers_of(graph, "color.h::emit") == set()

    def test_prototype_beside_an_inline_overload_reaches_its_body(self, tmp_path: Path) -> None:
        (tmp_path / "api.h").write_text(
            "void emit(const char* s);\ninline void emit(int n) { emit(\"n\"); }\n"
        )
        (tmp_path / "api.cc").write_text('#include "api.h"\nvoid emit(const char* s) { }\n')
        (tmp_path / "use.cpp").write_text('#include "api.h"\nvoid run() { emit("x"); }\n')
        graph = _build(tmp_path)
        assert _callers_of(graph, "api.cc::emit") == {"use.cpp::run", _id_at(graph, "api.h", 2)}

    def test_static_namesake_in_another_file_does_not_block_pairing(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "util.h").write_text("void canon(char* p);\n")
        (tmp_path / "util.cc").write_text('#include "util.h"\nvoid canon(char* p) { }\n')
        (tmp_path / "util_test.cc").write_text(
            '#include "util.h"\nnamespace {\nvoid canon(char* p) { ::canon(p); }\n}\n'
        )
        (tmp_path / "app.cc").write_text('#include "util.h"\nvoid run(char* p) { canon(p); }\n')
        graph = _build(tmp_path)
        assert "app.cc::run" in _callers_of(graph, "util.cc::canon")

    def test_platform_variants_of_a_method_stay_unlinked(self, tmp_path: Path) -> None:
        (tmp_path / "sub.h").write_text("struct Sub { int Finish(); };\n")
        for name in ("sub-posix.cc", "sub-win32.cc"):
            (tmp_path / name).write_text('#include "sub.h"\nint Sub::Finish() { return 0; }\n')
        (tmp_path / "run.cc").write_text(
            '#include "sub.h"\nint run(Sub* s) { return s->Finish(); }\n'
        )
        graph = _build(tmp_path)
        assert _callers_of(graph, "sub-posix.cc::Sub::Finish") == set()
        assert _callers_of(graph, "sub-win32.cc::Sub::Finish") == set()

    def test_recursion_through_the_prototype_is_a_self_edge(self, tmp_path: Path) -> None:
        (tmp_path / "walk.h").write_text("int walk(int n);\n")
        (tmp_path / "walk.c").write_text(
            '#include "walk.h"\nint walk(int n) { return n ? walk(n - 1) : 0; }\n'
        )
        graph = _build(tmp_path)
        assert _callers_of(graph, "walk.h::walk") == set()
        assert _callers_of(graph, "walk.c::walk") == {"walk.c::walk"}


class TestHeaderDefaultsReachTheDefinition:
    def test_a_header_default_is_admitted_by_the_definition(self, tmp_path: Path) -> None:
        (tmp_path / "f.h").write_text("void f(int a, int b = 0);\n")
        (tmp_path / "f.cc").write_text('#include "f.h"\nvoid f(int a, int b) { }\n')
        (tmp_path / "use.cc").write_text('#include "f.h"\nvoid run() { f(1); }\n')
        graph = _build(tmp_path)
        assert _callers_of(graph, "f.cc::f") == {"use.cc::run"}

    # A same-file call resolves on the definitions' set, whose default-bearing member is not
    # the representative: only a carried floor reaches it.
    def test_a_set_whose_first_member_is_undefined_still_lends_its_defaults(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "f.h").write_text(
            "void f(double d, int b);\n"
            "void f(int a, int b = 0);\n"
            "void f(const char* s, int b);\n"
        )
        (tmp_path / "f.cc").write_text(
            '#include "f.h"\nvoid f(const char* s, int b) { }\n'
            "void f(int a, int b) { }\n"
            "void run() { f(1); }\n"
        )
        graph = _build(tmp_path)
        assert _callers_of(graph, _id_at(graph, "f.cc", 3)) == {"f.cc::run"}
        assert _callers_of(graph, _id_at(graph, "f.cc", 2)) == set()


def _id_at(graph, path: str, line: int) -> str:
    return next(
        node
        for node, data in graph.nodes(data=True)
        if data.get("file_path") == path and data.get("start_line") == line
    )


class TestTypeDeclarationFlag:
    """``class Env;`` is a declaration too, and only the ``body`` field says so.

    Mechanics in ``parser._is_bodiless_cpp_type``.
    """

    def test_bodiless_type_is_marked(self, tmp_path: Path) -> None:
        (tmp_path / "builder.h").write_text(
            "namespace leveldb {\nclass Env;\nstruct Options;\nenum Level;\n}\n"
        )
        graph = _build(tmp_path)
        for name in ("Env", "Options", "Level"):
            assert graph.nodes[f"builder.h::{name}"]["is_declaration"] is True, name

    def test_type_with_a_body_is_not_marked(self, tmp_path: Path) -> None:
        (tmp_path / "env.h").write_text(
            "namespace leveldb {\nclass Env {\n public:\n  int Now();\n};\n}\n"
        )
        graph = _build(tmp_path)
        assert graph.nodes["env.h::Env"]["is_declaration"] is False

    def test_c_opaque_handle_typedef_stays_reportable(self, tmp_path: Path) -> None:
        # ``typedef struct Foo Foo;`` is C's opaque-handle idiom. Tag and
        # typedef name are one identifier, so the two query patterns match at
        # one position and a single symbol survives — the typedef name, which
        # is real API and must not be exempted as a forward declaration.
        (tmp_path / "ac.h").write_text(
            "typedef struct CBMAutomaton CBMAutomaton;\n"
            "typedef struct Impl_s Handle;\n"
            "struct Plain;\n"
        )
        graph = _build(tmp_path)
        assert graph.nodes["ac.h::CBMAutomaton"]["is_declaration"] is False
        assert graph.nodes["ac.h::Handle"]["is_declaration"] is False
        # Not a typedef, so still a plain forward declaration.
        assert graph.nodes["ac.h::Plain"]["is_declaration"] is True

    def test_definition_wins_whichever_order_they_appear_in(self, tmp_path: Path) -> None:
        # Declaration and definition share a symbol id, so the graph holds one
        # node and the last emission would otherwise win. Definition-*after*-
        # declaration passes either way; the reverse is the real case (seastar's
        # smp.hh defines smp_message_queue at 177 and re-declares it at 301) and
        # it silently reduced a 120-line class to a one-line declaration.
        decl, defn = "class Shape;", "class Shape {\n public:\n  int Area();\n};"
        for name, body in (
            ("decl_first.h", f"namespace geo {{\n{decl}\n{defn}\n}}\n"),
            ("def_first.h", f"namespace geo {{\n{defn}\n{decl}\n}}\n"),
        ):
            (tmp_path / name).write_text(body)
        graph = _build(tmp_path)
        for name in ("decl_first.h", "def_first.h"):
            node = graph.nodes[f"{name}::Shape"]
            assert node["is_declaration"] is False, name
            assert node["end_line"] > node["start_line"], name

    def test_the_definition_keeps_its_defines_edge(self, tmp_path: Path) -> None:
        # Skipping the declaration's ``add_node`` must not skip its file edge,
        # or the file stops defining a symbol it does define.
        (tmp_path / "def_first.h").write_text(
            "namespace geo {\nclass Shape {\n public:\n  int Area();\n};\nclass Shape;\n}\n"
        )
        graph = _build(tmp_path)
        assert graph.get_edge_data("def_first.h", "def_first.h::Shape") == {
            "edge_type": "defines"
        }

    def test_bodiless_template_type_is_marked(self, tmp_path: Path) -> None:
        # ``template <typename T> class Foo;`` — the wrapper node carries no
        # ``body`` field of its own, so the check has to ask the type it wraps
        # or every template reads as a declaration.
        (tmp_path / "t.hh").write_text(
            "template <typename T> class Foo;\n"
            "template <typename T> class Bar { int x; };\n"
            "template <typename... T>\nclass Multi;\n"
            "template <typename T> T fn() { return T(); }\n"
        )
        graph = _build(tmp_path)
        assert graph.nodes["t.hh::Foo"]["is_declaration"] is True
        assert graph.nodes["t.hh::Multi"]["is_declaration"] is True
        assert graph.nodes["t.hh::Bar"]["is_declaration"] is False
        assert graph.nodes["t.hh::fn"]["is_declaration"] is False


_DISK_HEADER = (
    "#pragma once\n#include <string>\n"
    "struct DiskInterface {\n  virtual int RemoveFile(const std::string& path) = 0;\n};\n"
)
_BUILDER_BODY = "struct Builder {\n  void Cleanup();\n  DiskInterface* disk_interface_;\n};\n"
_CLEANUP = (
    '#include "build.h"\n#include "disk.h"\n'
    'void Builder::Cleanup() { disk_interface_->RemoveFile("x"); }\n'
)


class TestForwardDeclaredClassKeepsItsFields:
    """A class declared ``struct Builder;`` beside its definition reads the definition's fields.

    Both share one id, so an out-of-line body's field receiver is typed from
    whichever the resolver takes for that id.
    """

    def _calls(self, tmp_path: Path, header: str) -> set[tuple[str, str]]:
        (tmp_path / "disk.h").write_text(_DISK_HEADER)
        (tmp_path / "build.h").write_text(header)
        (tmp_path / "build.cc").write_text(_CLEANUP)
        graph = _build(tmp_path)
        return {(u, v) for u, v, d in graph.edges(data=True) if d.get("edge_type") == "calls"}

    def test_a_forward_declaration_above_the_class(self, tmp_path: Path) -> None:
        header = (
            "#pragma once\nstruct DiskInterface;\nstruct Builder;\n"
            "struct Plan { Builder* b; };\n" + _BUILDER_BODY
        )
        assert ("build.cc::Builder::Cleanup", "disk.h::DiskInterface::RemoveFile") in self._calls(
            tmp_path, header
        )

    def test_a_forward_declaration_below_the_class(self, tmp_path: Path) -> None:
        header = "#pragma once\nstruct DiskInterface;\n" + _BUILDER_BODY + "struct Builder;\n"
        assert ("build.cc::Builder::Cleanup", "disk.h::DiskInterface::RemoveFile") in self._calls(
            tmp_path, header
        )

    def test_the_id_maps_to_the_definition_in_either_order(self) -> None:
        from repowise.core.ingestion.models import Symbol
        from repowise.core.ingestion.symbol_identity import symbols_by_id

        def sym(line: int, *, declaration: bool, kind: str = "struct") -> Symbol:
            return Symbol(
                id="s.h::S",
                name="S",
                qualified_name="S",
                kind=kind,
                signature="S",
                start_line=line,
                end_line=line,
                docstring=None,
                language="cpp",
                is_declaration=declaration,
            )

        decl, body = sym(1, declaration=True), sym(2, declaration=False)
        twin = sym(3, declaration=False)
        assert symbols_by_id([decl, body])["s.h::S"] is body
        assert symbols_by_id([body, decl])["s.h::S"] is body
        assert symbols_by_id([body, twin])["s.h::S"] is twin
        # Only the type it names outranks a forward declaration; anything else
        # keeps the plain last-listed rule.
        function = sym(4, declaration=False, kind="function")
        assert symbols_by_id([function, decl])["s.h::S"] is decl


# A header that names third-party and sibling types without defining them, then
# defines its own class: the shape of almost every large C++ header.
_FORWARD_HEADER = """#pragma once
class btCollisionDispatcher;
struct btDbvtBroadphase;
enum class Mode : int;
template <class T> class Holder;
namespace ai { class AIGraph; }
class World {
  class Impl;
 public:
  void tick(btCollisionDispatcher* d);
};
"""


class TestTypeDeclarationIsNoSymbolOfItsFile:
    """``class Env;`` keeps its graph node but is not what its file defines."""

    _FORWARD = frozenset(
        {"btCollisionDispatcher", "btDbvtBroadphase", "Mode", "Holder", "AIGraph", "Impl"}
    )

    def _parse(self, tmp_path: Path, files: dict[str, str]):
        for name, text in files.items():
            (tmp_path / name).write_text(text)
        parser = ASTParser()
        return {
            fi.path: parser.parse_file(fi, Path(fi.abs_path).read_bytes())
            for fi in FileTraverser(tmp_path).traverse()
        }

    def test_only_the_defined_class_is_stored(self, tmp_path: Path) -> None:
        from repowise.core.ingestion.symbol_identity import id_holders

        parsed = self._parse(tmp_path, {"world.hpp": _FORWARD_HEADER})["world.hpp"]
        assert {s.name for s in parsed.symbols if s.is_declaration} >= self._FORWARD
        stored = {s.name for s in id_holders(parsed.symbols)}
        assert not stored & self._FORWARD
        assert {"World", "tick", "ai"} <= stored

    def test_the_definition_in_another_header_is_stored(self, tmp_path: Path) -> None:
        from repowise.core.ingestion.symbol_identity import id_holders

        parsed = self._parse(
            tmp_path,
            {"world.hpp": _FORWARD_HEADER, "mode.hpp": "enum class Mode : int { A, B };\n"},
        )
        stored = {s.id for pf in parsed.values() for s in id_holders(pf.symbols)}
        assert "mode.hpp::Mode" in stored
        assert "world.hpp::Mode" not in stored

    def test_the_graph_keeps_the_declaration(self, tmp_path: Path) -> None:
        # Call resolution and dead code read it there, by ``is_declaration``.
        (tmp_path / "world.hpp").write_text(_FORWARD_HEADER)
        graph = _build(tmp_path)
        assert graph.nodes["world.hpp::btCollisionDispatcher"]["is_declaration"] is True

    def test_c_tag_declaration_is_not_stored_but_its_typedef_is(self, tmp_path: Path) -> None:
        from repowise.core.ingestion.symbol_identity import id_holders

        parsed = self._parse(
            tmp_path, {"h.c": "struct s;\ntypedef struct handle handle;\nstruct real { int x; };\n"}
        )["h.c"]
        assert {s.name for s in id_holders(parsed.symbols)} == {"handle", "real"}

    def test_a_c_prototype_sharing_the_id_keeps_its_row(self, tmp_path: Path) -> None:
        from repowise.core.ingestion.symbol_identity import id_holders

        source = "int stat(const char *p);\nstruct stat;\n"
        parsed = self._parse(tmp_path, {"f.c": source})["f.c"]
        assert [(s.name, s.kind) for s in id_holders(parsed.symbols)] == [("stat", "function")]

    def test_the_file_page_leads_with_the_defined_class(self, tmp_path: Path) -> None:
        import networkx as nx

        from repowise.core.generation.context_assembler import ContextAssembler
        from repowise.core.generation.models import GenerationConfig
        from repowise.core.generation.page_generator.file_facts import file_facts

        parsed = self._parse(tmp_path, {"world.hpp": _FORWARD_HEADER})["world.hpp"]
        graph = nx.DiGraph()
        graph.add_node("world.hpp")
        ctx = ContextAssembler(GenerationConfig()).assemble_file_page(
            parsed, graph, {}, {}, {}, _FORWARD_HEADER.encode()
        )
        assert not {s["name"] for s in ctx.symbols} & self._FORWARD
        assert file_facts(ctx)["defines"][0] == "`World`"


def _resolver(tmp_path: Path, files: dict[str, str], includes: dict[str, set[str]]):
    """A resolver over *files*, with the include map spelled out by hand."""
    from repowise.core.ingestion.call_resolver import CallResolver

    for name, text in files.items():
        (tmp_path / name).write_text(text)
    parser = ASTParser()
    parsed = {
        fi.path: parser.parse_file(fi, Path(fi.abs_path).read_bytes())
        for fi in FileTraverser(tmp_path).traverse()
    }
    targets = {**{path: set() for path in parsed}, **includes}
    return CallResolver(parsed, targets, repo_path=str(tmp_path)), parsed


def _symbol(parsed, path: str, name: str, *, declaration: bool):
    return next(
        s for s in parsed[path].symbols if s.name == name and s.is_declaration is declaration
    )


def _rows(parsed, name: str, paths: tuple[str, ...]):
    """Definition rows ``(file, index id, symbol)`` as ``_link_declarations`` builds them."""
    rows = []
    for path in paths:
        sym = _symbol(parsed, path, name, declaration=False)
        rows.append((path, sym.id, sym))
    return rows


class TestDefiningSet:
    """``_defining_set``: the one definition a declaration can mean, or None."""

    def test_the_one_definition_including_the_header_wins(self, tmp_path: Path) -> None:
        resolver, _ = _resolver(tmp_path, {}, {"a.cc": {"f.h"}})
        candidates = [("a.cc", "a.cc::f"), ("b.cc", "b.cc::f")]
        assert resolver._defining_set("f.h", None, candidates) == "a.cc::f"

    def test_two_including_definitions_refuse(self, tmp_path: Path) -> None:
        resolver, _ = _resolver(tmp_path, {}, {"a.cc": {"f.h"}, "b.cc": {"f.h"}})
        candidates = [("a.cc", "a.cc::f"), ("b.cc", "b.cc::f")]
        assert resolver._defining_set("f.h", None, candidates) is None

    def test_a_lone_free_function_pairs_without_an_include(self, tmp_path: Path) -> None:
        resolver, _ = _resolver(tmp_path, {}, {})
        assert resolver._defining_set("f.h", None, [("x.cc", "x.cc::f")]) == "x.cc::f"

    def test_a_lone_method_pairs_only_in_its_own_translation_unit(self, tmp_path: Path) -> None:
        resolver, _ = _resolver(tmp_path, {}, {})
        assert resolver._defining_set("f.h", "P", [("x.cc", "x.cc::P::f")]) is None
        assert resolver._defining_set("f.h", "P", [("f.cc", "f.cc::P::f")]) == "f.cc::P::f"

    def test_one_overload_set_is_one_definition(self, tmp_path: Path) -> None:
        """Two rows sharing one id are one set, not an ambiguity."""
        resolver, _ = _resolver(tmp_path, {}, {})
        assert resolver._defining_set("f.h", None, [("x.cc", "x.cc::f")] * 2) == "x.cc::f"

    def test_platform_variants_refuse(self, tmp_path: Path) -> None:
        resolver, _ = _resolver(tmp_path, {}, {})
        candidates = [("f-posix.cc", "f-posix.cc::f"), ("f-win32.cc", "f-win32.cc::f")]
        assert resolver._defining_set("f.h", None, candidates) is None


class TestCDefinitionOf:
    """``_c_definition_of``: a C-family prototype's definition, member by member."""

    def test_a_prototype_nothing_defines_pairs_with_nothing(self, tmp_path: Path) -> None:
        resolver, parsed = _resolver(tmp_path, {"f.h": "void f(int n);\n"}, {})
        decl = _symbol(parsed, "f.h", "f", declaration=True)
        assert resolver._c_definition_of("f.h", decl, decl.id, []) is None
        assert decl.id not in resolver.declaration_definitions

    def test_the_lone_definition_is_paired(self, tmp_path: Path) -> None:
        files = {"f.h": "void f(int n);\n", "f.cc": '#include "f.h"\nvoid f(int n) { }\n'}
        resolver, parsed = _resolver(tmp_path, files, {"f.cc": {"f.h"}})
        decl = _symbol(parsed, "f.h", "f", declaration=True)
        rows = _rows(parsed, "f", ("f.cc",))
        assert resolver._c_definition_of("f.h", decl, decl.id, rows) == "f.cc::f"

    def test_a_static_body_in_another_file_is_no_candidate(self, tmp_path: Path) -> None:
        files = {
            "f.h": "void f(int n);\n",
            "f.cc": '#include "f.h"\nvoid f(int n) { }\n',
            "t.cc": '#include "f.h"\nstatic void f(int n) { }\n',
        }
        resolver, parsed = _resolver(tmp_path, files, {"f.cc": {"f.h"}, "t.cc": {"f.h"}})
        decl = _symbol(parsed, "f.h", "f", declaration=True)
        both = _rows(parsed, "f", ("f.cc", "t.cc"))
        assert resolver._c_definition_of("f.h", decl, decl.id, both) == "f.cc::f"
        alone = _rows(parsed, "f", ("t.cc",))
        assert resolver._c_definition_of("f.h", decl, decl.id, alone) is None

    def test_an_anonymous_namespace_body_is_no_candidate(self, tmp_path: Path) -> None:
        files = {
            "f.h": "void f(int n);\n",
            "f.cc": '#include "f.h"\nvoid f(int n) { }\n',
            "t.cc": '#include "f.h"\nnamespace {\nvoid f(int n) { }\n}\n',
        }
        resolver, parsed = _resolver(tmp_path, files, {"f.cc": {"f.h"}, "t.cc": {"f.h"}})
        decl = _symbol(parsed, "f.h", "f", declaration=True)
        rows = _rows(parsed, "f", ("f.cc", "t.cc"))
        assert resolver._c_definition_of("f.h", decl, decl.id, rows) == "f.cc::f"

    def test_a_member_of_its_own_overload_set_is_no_candidate(self, tmp_path: Path) -> None:
        """A row under the prototype's own index id is another member of its set."""
        files = {"f.h": "void f(int n);\n", "x.cc": "void f(int n) { }\n"}
        resolver, parsed = _resolver(tmp_path, files, {})
        decl = _symbol(parsed, "f.h", "f", declaration=True)
        body = _symbol(parsed, "x.cc", "f", declaration=False)
        assert resolver._c_definition_of("f.h", decl, decl.id, [("x.cc", decl.id, body)]) is None

    def test_a_same_file_definition_is_already_the_prototype(self, tmp_path: Path) -> None:
        resolver, parsed = _resolver(tmp_path, {"f.c": "void f(int n);\nvoid f(int n) { }\n"}, {})
        decl = _symbol(parsed, "f.c", "f", declaration=True)
        body = _symbol(parsed, "f.c", "f", declaration=False)
        assert decl.id == body.id
        assert resolver._c_definition_of("f.c", decl, decl.id, [("f.c", body.id, body)]) is None

    def test_the_body_with_the_declared_parameters_that_sees_the_header_wins(
        self, tmp_path: Path
    ) -> None:
        """Both bodies include the header; only one has its parameter list."""
        files = {
            "f.h": "void f(const char* s);\n",
            "a.cc": '#include "f.h"\nvoid f(const char* s) { }\n',
            "b.cc": '#include "f.h"\nvoid f(int style) { }\n',
        }
        resolver, parsed = _resolver(tmp_path, files, {"a.cc": {"f.h"}, "b.cc": {"f.h"}})
        decl = _symbol(parsed, "f.h", "f", declaration=True)
        rows = _rows(parsed, "f", ("a.cc", "b.cc"))
        assert resolver._c_definition_of("f.h", decl, decl.id, rows) == "a.cc::f"

    def test_platform_variants_of_one_signature_stay_unpaired(self, tmp_path: Path) -> None:
        files = {
            "f.h": "void f(int n);\n",
            "f-posix.cc": '#include "f.h"\nvoid f(int n) { }\n',
            "f-win32.cc": '#include "f.h"\nvoid f(int n) { }\n',
        }
        includes = {"f-posix.cc": {"f.h"}, "f-win32.cc": {"f.h"}}
        resolver, parsed = _resolver(tmp_path, files, includes)
        decl = _symbol(parsed, "f.h", "f", declaration=True)
        rows = _rows(parsed, "f", ("f-posix.cc", "f-win32.cc"))
        assert resolver._c_definition_of("f.h", decl, decl.id, rows) is None


class TestBodyOutsideItsNamespace:
    """``int geo::Area(int) {}`` reads as a member of a type ``geo``."""

    HEADER = "namespace geo {\nint Area(int r);\nint Area(double r);\n}\nnamespace a::b { int Deep(); }\n"
    SOURCE = (
        '#include "geo.h"\n'
        "int geo::Area(int r) { return r; }\n"
        "int geo::Area(double r) { return 1; }\n"
        "int a::b::Deep() { return 2; }\n"
    )

    def test_the_declaration_is_paired_with_it(self, tmp_path: Path) -> None:
        (tmp_path / "geo.h").write_text(self.HEADER)
        (tmp_path / "geo.cpp").write_text(self.SOURCE)
        nodes = _build(tmp_path).nodes
        assert nodes["geo.h::Area#1(int)"]["defined_by"] == "geo.cpp::geo::Area#1(int)"
        assert nodes["geo.h::Area#1(double)"]["defined_by"] == "geo.cpp::geo::Area#1(double)"
        assert nodes["geo.h::Deep"]["defined_by"] == "geo.cpp::b::Deep"

    def test_a_member_of_a_class_is_no_body_of_it(self, tmp_path: Path) -> None:
        (tmp_path / "geo.h").write_text("namespace geo { int Area(int r); }\nint Area2(int r);\n")
        (tmp_path / "other.cpp").write_text(
            "class geo { int Area(int r); };\nint geo::Area(int r) { return r; }\n"
            "class K { int Area2(int r); };\nint K::Area2(int r) { return r; }\n"
        )
        nodes = _build(tmp_path).nodes
        assert "defined_by" not in nodes["geo.h::Area"]
        assert "defined_by" not in nodes["geo.h::Area2"]

    def test_the_whole_namespace_counts(self, tmp_path: Path) -> None:
        (tmp_path / "left.h").write_text("namespace left::api { int run(); }\n")
        (tmp_path / "right.h").write_text("namespace right::api { int run(); int stop(); }\n")
        (tmp_path / "right.cpp").write_text(
            '#include "left.h"\n#include "right.h"\nint right::api::run() { return 1; }\n'
            "namespace right { int api::stop() { return 2; } }\n"
        )
        nodes = _build(tmp_path).nodes
        assert "defined_by" not in nodes["left.h::run"]
        assert nodes["right.h::run"]["defined_by"] == "right.cpp::api::run"
        assert nodes["right.h::stop"]["defined_by"] == "right.cpp::api::stop"

    def test_the_body_has_to_see_the_header(self, tmp_path: Path) -> None:
        (tmp_path / "geo.h").write_text("namespace geo { int Area(); int Side(); }\n")
        (tmp_path / "all.h").write_text('#include "geo.h"\n')
        (tmp_path / "far.cpp").write_text("int geo::Area() { return 1; }\n")
        (tmp_path / "near.cpp").write_text('#include "all.h"\nint geo::Side() { return 1; }\n')
        nodes = _build(tmp_path).nodes
        assert "defined_by" not in nodes["geo.h::Area"]
        assert nodes["geo.h::Side"]["defined_by"] == "near.cpp::geo::Side"

    def test_a_type_elsewhere_with_the_name_of_the_namespace_does_not_matter(self, tmp_path: Path) -> None:
        (tmp_path / "geo.h").write_text("namespace geo { int Area(); }\n")
        (tmp_path / "geo.cpp").write_text('#include "geo.h"\nint geo::Area() { return 1; }\n')
        (tmp_path / "vendor.cpp").write_text("namespace vendor { struct geo {}; }\n")
        assert _build(tmp_path).nodes["geo.h::Area"]["defined_by"] == "geo.cpp::geo::Area"

    def test_a_using_behind_the_body_does_not_count(self, tmp_path: Path) -> None:
        (tmp_path / "a.h").write_text("namespace a::inner { int f(); int g(); }\n")
        (tmp_path / "b.h").write_text("namespace b::inner { int f(); int g(); }\n")
        (tmp_path / "all.cpp").write_text(
            '#include "a.h"\n#include "b.h"\nusing namespace a;\nint inner::f() { return 1; }\n'
            "using namespace b;\nnamespace own = b::inner;\nint own::g() { return 1; }\n"
        )
        nodes = _build(tmp_path).nodes
        assert nodes["a.h::f"]["defined_by"] == "all.cpp::inner::f"
        assert "defined_by" not in nodes["b.h::f"]
        assert nodes["b.h::g"]["defined_by"] == "all.cpp::own::g"

    @pytest.mark.parametrize("bodies", [("uart",), ("gpio",), ("gpio", "uart")])
    def test_two_functions_with_one_id_stay_open(self, tmp_path: Path, bodies: tuple[str, ...]) -> None:
        (tmp_path / "drv.h").write_text(
            "namespace gpio { int init(int); }\nnamespace uart { int init(int); }\n"
        )
        (tmp_path / "use.cpp").write_text(
            '#include "drv.h"\nint g() { return gpio::init(1); }\nint u() { return uart::init(1); }\n'
        )
        for space in bodies:
            (tmp_path / f"{space}.cpp").write_text(f'#include "drv.h"\nint {space}::init(int a) {{ return a; }}\n')
        graph = _build(tmp_path)
        assert "defined_by" not in graph.nodes["drv.h::init"]
        for caller, space in (("g", "gpio"), ("u", "uart")):
            wanted = f"{space}.cpp::{space}::init" if space in bodies else "drv.h::init"
            assert graph.has_edge(f"use.cpp::{caller}", wanted)
            other = "uart" if space == "gpio" else "gpio"
            assert not graph.has_edge(f"use.cpp::{caller}", f"{other}.cpp::{other}::init")

    def test_a_body_in_a_test_does_not_count_beside_the_shipped_one(self, tmp_path: Path) -> None:
        (tmp_path / "tests").mkdir()
        (tmp_path / "p.h").write_text("namespace p { int look(int); }\n")
        (tmp_path / "p1.cpp").write_text('#include "p.h"\nint p::look(int a) { return 1; }\n')
        (tmp_path / "tests/stub.cpp").write_text('#include "../p.h"\nint p::look(int a) { return 2; }\n')
        assert _build(tmp_path).nodes["p.h::look"]["defined_by"] == "p1.cpp::p::look"

    def test_the_namespace_is_named_in_another_way(self, tmp_path: Path) -> None:
        (tmp_path / "geo.h").write_text(
            "namespace outer::inner { int used(); int aliased(); int both(); }\n"
        )
        (tmp_path / "apart.h").write_text("namespace apart::inner { int used(); }\n")
        (tmp_path / "geo.cpp").write_text(
            '#include "geo.h"\n#include "apart.h"\nusing namespace outer;\n'
            "namespace deep = outer::inner;\n"
            "int inner::used() { return 1; }\nint deep::aliased() { return 1; }\n"
            "namespace outer { namespace in = inner; int in::both() { return 1; } }\n"
            "void g() { using namespace apart; }\n"
        )
        nodes = _build(tmp_path).nodes
        assert nodes["geo.h::used"]["defined_by"] == "geo.cpp::inner::used"
        assert nodes["geo.h::aliased"]["defined_by"] == "geo.cpp::deep::aliased"
        assert nodes["geo.h::both"]["defined_by"] == "geo.cpp::in::both"
        assert "defined_by" not in nodes["apart.h::used"]
