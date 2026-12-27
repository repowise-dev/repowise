"""C++ calls written through a type name: function-style casts, constructions and aliases.

A construction binds the one user constructor its argument count fits (none on
a tie or when none fits), and a cast through an alias of a non-class or library
type draws no edge.
"""

from __future__ import annotations

from pathlib import Path

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder

_PIECE = """#pragma once
#include <string>
struct Piece {
  Piece() {}
  Piece(const std::string& s) {}
  Piece(const char* s) {}
  Piece(const char* s, int n) {}
};
"""


def _build(repo: Path):
    traverser = FileTraverser(repo)
    parser = ASTParser()
    builder = GraphBuilder(repo_path=repo)
    for fi in traverser.traverse():
        builder.add_file(parser.parse_file(fi, Path(fi.abs_path).read_bytes()))
    return builder.build()


def _callees_of(graph, symbol_id: str) -> set[str]:
    return {
        succ
        for succ in graph.successors(symbol_id)
        if graph[symbol_id][succ].get("edge_type") == "calls"
    }


def _callee_lines(graph, symbol_id: str) -> set[tuple[str, int]]:
    return {
        (graph.nodes[c]["kind"], graph.nodes[c]["start_line"])
        for c in _callees_of(graph, symbol_id)
    }


def test_one_argument_construction_binds_the_constructor_that_fits(tmp_path: Path) -> None:
    (tmp_path / "slot.h").write_text(
        "struct Slot {\n  Slot() = default;\n  explicit Slot(int v) : v_(v) {}\n"
        "  static Slot Make(int v) { return Slot(v); }\n  int v_;\n};\n"
    )
    graph = _build(tmp_path)
    assert _callee_lines(graph, "slot.h::Slot::Make") == {("method", 3)}


def test_an_argument_nobody_knows_leaves_the_constructors_a_tie(tmp_path: Path) -> None:
    (tmp_path / "piece.h").write_text(_PIECE)
    (tmp_path / "graph.cc").write_text(
        '#include "piece.h"\nconst char* Name();\n'
        "void Known() { Piece a = Piece(Name()); }\nvoid Use() { Piece a = Piece(Other()); }\n"
    )
    graph = _build(tmp_path)
    assert _callee_lines(graph, "graph.cc::Known") == {("function", 2), ("method", 6)}
    assert _callees_of(graph, "graph.cc::Use") == set()


def test_argument_types_break_a_constructor_tie(tmp_path: Path) -> None:
    (tmp_path / "piece.h").write_text(_PIECE)
    (tmp_path / "graph.cc").write_text("void Use(const char* p) { Piece a = Piece(p); }\n")
    graph = _build(tmp_path)
    assert _callee_lines(graph, "graph.cc::Use") == {("method", 6)}


def test_two_argument_construction_binds_the_constructor(tmp_path: Path) -> None:
    (tmp_path / "piece.h").write_text(_PIECE)
    (tmp_path / "lexer.cc").write_text("void Lex(const char* p) { Piece a = Piece(p, 3); }\n")
    graph = _build(tmp_path)
    assert _callee_lines(graph, "lexer.cc::Lex") == {("method", 7)}


def test_construction_through_a_forward_declared_class_binds_by_argument_count(
    tmp_path: Path,
) -> None:
    # The included header only forward-declares the class; its body is elsewhere.
    (tmp_path / "piece.h").write_text(_PIECE)
    (tmp_path / "fwd.h").write_text(
        "#pragma once\nstruct Piece;\nstruct Options {\n  Options() : n(0) {}\n  int n;\n};\n"
    )
    (tmp_path / "put.cc").write_text(
        '#include "fwd.h"\n'
        "void Put(const char* k, int n) { Piece a = Piece(k, n); }\n"
        "void Empty() { Piece a = Piece(); }\n"
        "void Opts() { Options o = Options(); }\n"
    )
    graph = _build(tmp_path)
    assert _callee_lines(graph, "put.cc::Put") == {("method", 7)}
    assert _callee_lines(graph, "put.cc::Empty") == {("method", 4)}
    assert _callee_lines(graph, "put.cc::Opts") == {("method", 4)}


def test_no_fitting_constructor_draws_no_edge(tmp_path: Path) -> None:
    # A class with constructors: none of another arity, and not the class node.
    (tmp_path / "types.h").write_text(
        "#pragma once\nstruct Plain {\n  int a;\n  int b;\n};\n"
        "struct Vec {\n  Vec() {}\n  Vec(float x, float y, float z) {}\n};\n"
    )
    (tmp_path / "use.cc").write_text(
        '#include "types.h"\n'
        "void Make() { Plain p = Plain(); }\n"
        "void Two(float x) { Vec v = Vec(x, x); }\n"
        "void Three(float x) { Vec v = Vec(x, x, x); }\n"
    )
    graph = _build(tmp_path)
    assert _callees_of(graph, "use.cc::Make") == {"types.h::Plain"}
    assert _callees_of(graph, "use.cc::Two") == set()
    assert _callee_lines(graph, "use.cc::Three") == {("method", 8)}


def test_default_arguments_admit_a_shorter_construction(tmp_path: Path) -> None:
    (tmp_path / "color.h").write_text(
        "#pragma once\nstruct Color {\n  Color() {}\n  Color(int r, int g, int b, int a = 255) {}\n};\n"
    )
    (tmp_path / "use.cc").write_text(
        '#include "color.h"\nvoid Red() { Color c = Color(255, 0, 0); }\n'
    )
    graph = _build(tmp_path)
    assert _callee_lines(graph, "use.cc::Red") == {("method", 4)}


def test_defaults_on_the_declaration_count_for_an_out_of_line_constructor(tmp_path: Path) -> None:
    (tmp_path / "slice.h").write_text(
        "#pragma once\nstruct Slice {\n  Slice(const char* s, int n = 0);\n  const char* d;\n};\n"
        "inline Slice::Slice(const char* s, int n) : d(s) {}\n"
    )
    (tmp_path / "use.cc").write_text(
        '#include "slice.h"\nvoid One() { Slice s = Slice("x"); }\n'
        'void Two() { Slice s = Slice("x", 1); }\n'
    )
    graph = _build(tmp_path)
    assert _callees_of(graph, "use.cc::One") == {"slice.h::Slice::Slice"}
    assert _callees_of(graph, "use.cc::Two") == {"slice.h::Slice::Slice"}


def test_cast_through_a_non_class_alias_is_not_a_call(tmp_path: Path) -> None:
    (tmp_path / "map.h").write_text(
        "#include <cstdint>\n#include <utility>\n"
        "struct Map {\n  using size_type = uint32_t;\n"
        "  using value_type = std::pair<int, int>;\n"
        "  size_type Slot(unsigned long h) { return size_type(h); }\n"
        "  value_type Pair() { return value_type(); }\n};\n"
    )
    graph = _build(tmp_path)
    assert _callees_of(graph, "map.h::Map::Slot") == set()
    assert _callees_of(graph, "map.h::Map::Pair") == set()


def test_cast_through_an_alias_of_a_repo_class_keeps_the_alias(tmp_path: Path) -> None:
    (tmp_path / "view.h").write_text(
        "template <typename C> class basic_view {\n public:\n"
        "  basic_view(const C* p) : p_(p) {}\n  const C* p_;\n};\n"
        "using view = basic_view<char>;\n"
    )
    (tmp_path / "use.cc").write_text('#include "view.h"\nvoid Show() { auto v = view("x"); }\n')
    graph = _build(tmp_path)
    assert _callees_of(graph, "use.cc::Show") == {"view.h::view"}


def test_a_name_local_to_another_files_function_is_no_rival(tmp_path: Path) -> None:
    (tmp_path / "view.h").write_text("struct text {};\nusing view = text;\n")
    (tmp_path / "other_test.cc").write_text(
        "void Case() {\n  struct local {\n    using view = int;\n  };\n}\n"
    )
    (tmp_path / "use.cc").write_text("void Show() { auto v = view(); }\n")
    graph = _build(tmp_path)
    assert _callees_of(graph, "use.cc::Show") == {"view.h::view"}


def test_alias_chains_and_inline_struct_typedefs(tmp_path: Path) -> None:
    (tmp_path / "types.h").write_text(
        "struct base {};\nusing mid = base;\nusing top = mid;\n"
        "typedef struct {\n  int x;\n} point;\n"
        "typedef struct {\n  int y;\n} *point_ptr;\n"
        "struct type {};\n"
        "template <typename C> struct impl { using type = C; };\n"
        "template <typename C> using member = typename impl<C>::type;\n"
    )
    (tmp_path / "use.cc").write_text(
        '#include "types.h"\n'
        "void Chain() { auto t = top(); }\n"
        "void Inline() { auto p = point(); }\n"
        "void Pointer(void* v) { auto p = point_ptr(v); }\n"
        "void Member(int v) { auto m = member<int>(v); }\n"
    )
    graph = _build(tmp_path)
    assert _callees_of(graph, "use.cc::Chain") == {"types.h::top"}
    assert _callees_of(graph, "use.cc::Inline") == {"types.h::point"}
    assert _callees_of(graph, "use.cc::Pointer") == set()
    assert _callees_of(graph, "use.cc::Member") == set()


def test_a_nested_class_construction_binds_its_constructor(tmp_path: Path) -> None:
    (tmp_path / "pool.h").write_text(
        "#pragma once\nstruct Pool {\n  struct Slot {\n    Slot() = default;\n"
        "    Slot(int v, int w) {}\n  };\n};\n"
    )
    (tmp_path / "use.cc").write_text(
        '#include "pool.h"\nPool::Slot Make() { return Pool::Slot(1, 2); }\n'
        "Pool::Slot Empty() { return Pool::Slot(); }\n"
    )
    graph = _build(tmp_path)
    assert _callee_lines(graph, "use.cc::Make") == {("method", 5)}
    assert _callee_lines(graph, "use.cc::Empty") == {("method", 4)}


def test_a_constructor_defined_in_a_source_file_keeps_its_header_siblings(tmp_path: Path) -> None:
    (tmp_path / "foo.h").write_text(
        "#pragma once\nstruct Foo {\n  Foo(int a);\n  Foo(int a, int b) {}\n};\n"
    )
    (tmp_path / "foo.cc").write_text(
        '#include "foo.h"\nFoo::Foo(int a) {}\n'
        "void Pair() { Foo f = Foo(1, 2); }\n"
        "void One() { Foo f = Foo(1); }\n"
    )
    graph = _build(tmp_path)
    assert _callee_lines(graph, "foo.cc::Pair") == {("method", 4)}
    assert _callees_of(graph, "foo.cc::One") == {"foo.cc::Foo::Foo"}


def test_a_class_local_to_a_member_body_lends_no_constructor(tmp_path: Path) -> None:
    (tmp_path / "t.h").write_text(
        "#pragma once\nstruct T {\n  void m() {\n    struct T {\n      T(int) {}\n    };\n  }\n"
        "  T() {}\n};\n"
    )
    (tmp_path / "use.cc").write_text(
        '#include "t.h"\nT Copy(const T& x) { return T(x); }\nT Make() { return T(); }\n'
    )
    graph = _build(tmp_path)
    # A copy of a T runs T's implicit copy constructor, which the class names.
    assert _callees_of(graph, "use.cc::Copy") == {"t.h::T"}
    assert _callee_lines(graph, "use.cc::Make") == {("method", 8)}


def test_constructions_through_the_repo_wide_tier_bind_by_argument_count(tmp_path: Path) -> None:
    # The out-of-line definition makes the repo-wide tier see several
    # constructor ids, so it used to answer with the class itself.
    (tmp_path / "vec.h").write_text(
        "#pragma once\nclass Vec {\n public:\n  Vec() = default;\n"
        "  Vec(const Vec& o) = default;\n  Vec(float x, float y, float z);\n};\n"
        "struct Pair { int a; int b; };\n"
    )
    (tmp_path / "vec.inl").write_text("Vec::Vec(float x, float y, float z) {}\n")
    (tmp_path / "use.cc").write_text(
        "Vec Make(float a) { return Vec(a, a, a); }\n"
        "Vec Zero() { return Vec(); }\n"
        "Pair Two() { return Pair(1, 2); }\n"
    )
    graph = _build(tmp_path)
    (made,) = _callees_of(graph, "use.cc::Make")
    assert graph.nodes[made]["kind"] == "method" and made.endswith("Vec::Vec")
    assert _callee_lines(graph, "use.cc::Zero") == {("method", 4)}
    assert _callees_of(graph, "use.cc::Two") == {"vec.h::Pair"}


def test_a_class_without_constructors_is_named_by_its_class_node(tmp_path: Path) -> None:
    # Value-initialisation and aggregate-style construction run no user code.
    (tmp_path / "cfg.h").write_text(
        "#pragma once\nstruct Config {\n  int jobs;\n};\n"
        "struct Wrap {\n  struct Inner {\n    int v;\n  };\n};\n"
    )
    (tmp_path / "use.cc").write_text(
        '#include "cfg.h"\n'
        "Config Fresh() { return Config(); }\n"
        "Config Jobs(int n) { return Config(n); }\n"
        "Wrap::Inner Nested() { return Wrap::Inner(); }\n"
    )
    graph = _build(tmp_path)
    assert _callees_of(graph, "use.cc::Fresh") == {"cfg.h::Config"}
    assert _callees_of(graph, "use.cc::Jobs") == {"cfg.h::Config"}
    assert _callee_lines(graph, "use.cc::Nested") == {("struct", 6)}


_LOCK = """#pragma once
namespace db {
class Mutex {};
class Lock {
 public:
  explicit Lock(Mutex* mu) : mu_(mu) {}
  Lock(Mutex* mu, int tries) : mu_(mu) {}
  Mutex* mu_;
};
struct Range {
  int lo;
  int hi;
};
template <typename T>
struct Box {
  explicit Box(T v) : v_(v) {}
  T v_;
};
using Guard = Lock;
}
"""


def test_new_expressions_bind_the_constructor_that_fits(tmp_path: Path) -> None:
    (tmp_path / "lock.h").write_text(_LOCK)
    (tmp_path / "use.cc").write_text(
        '#include "lock.h"\n'
        "void One(db::Mutex* m) { auto* l = new db::Lock(m); }\n"
        "void Two(db::Mutex* m) { auto* l = new db::Lock{m, 3}; }\n"
        "void Three(db::Mutex* m) { auto* l = new db::Lock(m, 1, 2); }\n"
    )
    graph = _build(tmp_path)
    assert _callee_lines(graph, "use.cc::One") == {("method", 6)}
    assert _callee_lines(graph, "use.cc::Two") == {("method", 7)}
    # No constructor takes three arguments.
    assert _callees_of(graph, "use.cc::Three") == set()


def test_variable_declarations_bind_the_constructor_that_fits(tmp_path: Path) -> None:
    (tmp_path / "lock.h").write_text(_LOCK)
    (tmp_path / "use.cc").write_text(
        '#include "lock.h"\n'
        "namespace db {\n"
        "Mutex mu;\n"
        "void Paren() { Lock l(&mu); }\n"
        "void Brace() { const Lock l{&mu, 2}; }\n"
        "void Both() { Lock a(&mu), b(&mu, 4); }\n"
        "void Declares() { Lock l(); }\n"
        "void Pointer(Lock* other) { Lock* p(other); }\n"
        "}\n"
    )
    graph = _build(tmp_path)
    assert _callee_lines(graph, "use.cc::Paren") == {("method", 6)}
    assert _callee_lines(graph, "use.cc::Brace") == {("method", 7)}
    assert _callee_lines(graph, "use.cc::Both") == {("method", 6), ("method", 7)}
    # ``Lock l();`` declares a function, and ``Lock* p(x)`` copies a pointer.
    assert _callees_of(graph, "use.cc::Declares") == set()
    assert _callees_of(graph, "use.cc::Pointer") == set()


def test_brace_construction_of_an_aggregate_names_its_class(tmp_path: Path) -> None:
    (tmp_path / "lock.h").write_text(_LOCK)
    (tmp_path / "use.cc").write_text(
        '#include "lock.h"\n'
        "int Span() { auto r = db::Range{1, 2}; return r.hi; }\n"
        "int Local() { db::Range r{1, 2}; return r.lo; }\n"
        "void Temp(db::Mutex* m) { auto l = db::Lock{m}; }\n"
    )
    graph = _build(tmp_path)
    assert _callee_lines(graph, "use.cc::Span") == {("struct", 10)}
    assert _callee_lines(graph, "use.cc::Local") == {("struct", 10)}
    assert _callee_lines(graph, "use.cc::Temp") == {("method", 6)}


def test_templates_builtins_and_auto_draw_no_construction_edge(tmp_path: Path) -> None:
    (tmp_path / "lock.h").write_text(_LOCK)
    (tmp_path / "use.cc").write_text(
        '#include "lock.h"\n'
        "namespace db {\n"
        "void Tmpl() { Box<int> b(1); auto* p = new Box<int>(2); }\n"
        "void Builtin() { int i(3); unsigned u{4}; }\n"
        "void Deduced(Mutex* m) { auto l(m); }\n"
        "void Aliased(Mutex* m) { Guard g(m); }\n"
        "}\n"
    )
    graph = _build(tmp_path)
    for fn in ("Tmpl", "Builtin", "Deduced"):
        assert _callees_of(graph, f"use.cc::{fn}") == set(), fn
    # An alias of a class makes one of the class.
    assert _callee_lines(graph, "use.cc::Aliased") == {("method", 6)}


def test_a_declaration_whose_type_names_a_function_draws_no_edge(tmp_path: Path) -> None:
    # Only a class or its constructor is built; a same-named function never runs.
    (tmp_path / "use.cc").write_text(
        "int Widget(int v) { return v; }\ntypedef int Widget_t;\nvoid Use() { Widget w(3); }\n"
    )
    graph = _build(tmp_path)
    assert _callees_of(graph, "use.cc::Use") == set()


def test_a_construction_tie_draws_no_edge(tmp_path: Path) -> None:
    # The argument's type is unknown, so three one-argument constructors stay tied.
    (tmp_path / "piece.h").write_text(_PIECE)
    (tmp_path / "use.cc").write_text(
        '#include "piece.h"\nvoid Use() { Piece a(Next()); Piece* b = new Piece{Next()}; }\n'
    )
    graph = _build(tmp_path)
    assert _callees_of(graph, "use.cc::Use") == set()


def test_a_typed_argument_breaks_a_construction_tie(tmp_path: Path) -> None:
    (tmp_path / "piece.h").write_text(_PIECE)
    (tmp_path / "use.cc").write_text(
        '#include "piece.h"\nvoid Use(const char* p) { Piece a(p); Piece* b = new Piece{p}; }\n'
    )
    graph = _build(tmp_path)
    assert _callee_lines(graph, "use.cc::Use") == {("method", 6)}


def test_a_deleted_or_private_copy_constructor_is_no_rival_outside_its_class(
    tmp_path: Path,
) -> None:
    (tmp_path / "lock.h").write_text(
        "#pragma once\n"
        "class Mutex {};\n"
        "class Lock {\n"
        " public:\n"
        "  explicit Lock(Mutex* mu) : mu_(mu) {}\n"
        "  Lock(Lock&&) = delete;\n"
        "  static Lock* Again() { return new Lock(Pick()); }\n"
        " private:\n"
        "  Lock(const Lock&);\n"
        "  Mutex* mu_;\n"
        "};\n"
    )
    (tmp_path / "use.cc").write_text(
        '#include "lock.h"\n'
        "Mutex mu;\n"
        "void Guard() { Lock l(&mu); }\n"
        "Lock* Make() { return new Lock(&mu); }\n"
    )
    graph = _build(tmp_path)
    assert _callee_lines(graph, "use.cc::Guard") == {("method", 5)}
    assert _callee_lines(graph, "use.cc::Make") == {("method", 5)}
    # A member may run the private copy constructor: with an untyped argument, a tie.
    assert _callees_of(graph, "lock.h::Lock::Again") == set()


def test_a_neighbours_delete_on_the_same_line_leaves_a_constructor_live(tmp_path: Path) -> None:
    (tmp_path / "d.h").write_text(
        "#pragma once\nstruct D {\n  D(int) {} D(const D&) = delete;\n  D& operator=(const D&) = delete;\n};\n"
    )
    (tmp_path / "use.cc").write_text('#include "d.h"\nvoid Use() { D d(1); }\n')
    graph = _build(tmp_path)
    assert _callee_lines(graph, "use.cc::Use") == {("method", 3)}


def test_a_class_with_a_friend_keeps_its_private_constructors(tmp_path: Path) -> None:
    # The friend may build the private one, which fits the count exactly.
    (tmp_path / "f.h").write_text(
        "#pragma once\nclass F {\n  F(long v) {}\n  friend void Make();\n"
        " public:\n  F(int a, int b = 0) {}\n};\n"
    )
    (tmp_path / "use.cc").write_text('#include "f.h"\nvoid Make() { F f(1L); }\n')
    graph = _build(tmp_path)
    assert _callee_lines(graph, "use.cc::Make") == {("method", 3)}


def test_overload_narrowing_never_returns_to_a_deleted_constructor(tmp_path: Path) -> None:
    # Exact arity would pick the deleted copy; the defaulted constructor is what runs.
    (tmp_path / "t.h").write_text(
        "#pragma once\nstruct T {\n  T(const T&) = delete;\n  T(int a, int b = 0) {}\n};\n"
    )
    (tmp_path / "use.cc").write_text('#include "t.h"\nvoid Use() { T t{1}; }\n')
    graph = _build(tmp_path)
    assert _callee_lines(graph, "use.cc::Use") == {("method", 4)}


def test_array_new_with_an_initializer_is_not_one_construction(tmp_path: Path) -> None:
    (tmp_path / "t.h").write_text(
        "#pragma once\nstruct T {\n  T() {}\n  T(int a) {}\n  T(int a, int b) {}\n};\n"
    )
    (tmp_path / "use.cc").write_text('#include "t.h"\nvoid Use() { auto* p = new T[3]{1, 2}; }\n')
    graph = _build(tmp_path)
    assert _callees_of(graph, "use.cc::Use") == set()
