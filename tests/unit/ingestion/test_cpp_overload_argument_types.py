"""A C++ call on same-arity overloads binds the member its argument types reach best.

Before, the overload phases chose by argument count only, and a tie fell to
the first member in declaration order: ``SwapEndian(&u)`` with ``u`` an
``unsigned int`` bound ``SwapEndian(unsigned short*)``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import tree_sitter_cpp
from tree_sitter import Language, Parser

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder
from repowise.core.ingestion.parser_helpers import _cpp_explicit_template_call, _cpp_number_type


def _edges(root: Path, files: dict[str, str]) -> set[tuple[str, str]]:
    for name, text in files.items():
        (root / name).write_text(text)
    traverser, parser, builder = FileTraverser(root), ASTParser(), GraphBuilder(repo_path=root)
    for fi in traverser.traverse():
        builder.add_file(parser.parse_file(fi, Path(fi.abs_path).read_bytes()))
    graph = builder.build()
    return {(s, t) for s, t, d in graph.edges(data=True) if d.get("edge_type") == "calls"}


def _callees(edges: set[tuple[str, str]], caller: str) -> set[str]:
    return {t.split("::", 1)[1] for s, t in edges if s == caller}


_SCALARS = (
    "#pragma once\n#include <stdint.h>\n"
    "void F(short a);\nvoid F(int a);\nvoid F(double a);\nvoid F(const char* a);\nvoid F(bool a);\n"
    "int Digits(uint32_t n);\nint Digits(uint64_t n);\n"
    "void Swap(unsigned short* v);\nvoid Swap(unsigned int* v);\nvoid Swap(float* v);\n"
)


class TestLiteralsAndLocals:
    @pytest.mark.parametrize(
        ("argument", "member"),
        [
            ("1", "F#1(int)"),
            ("2.0", "F#1(double)"),
            ('"s"', "F#1(char*)"),
            ("true", "F#1(bool)"),
            ("'c'", "F#1(int)"),  # promoted, over the conversions to short and double
            ("1.5f", "F#1(double)"),  # promoted
        ],
    )
    def test_a_literal_picks_its_type(self, tmp_path: Path, argument: str, member: str) -> None:
        edges = _edges(
            tmp_path,
            {"s.h": _SCALARS, "run.cc": f'#include "s.h"\nvoid Run() {{ F({argument}); }}\n'},
        )
        assert _callees(edges, "run.cc::Run") == {member}

    def test_a_typed_parameter_picks_its_width(self, tmp_path: Path) -> None:
        run = (
            '#include "s.h"\n'
            "void Wide(uint64_t big) { Digits(big); }\n"
            "void Narrow(uint32_t small) { Digits(small); }\n"
        )
        edges = _edges(tmp_path, {"s.h": _SCALARS, "run.cc": run})
        assert _callees(edges, "run.cc::Wide") == {"Digits#1(uint64_t)"}
        assert _callees(edges, "run.cc::Narrow") == {"Digits#1(uint32_t)"}

    def test_the_address_of_a_local_or_a_field_is_its_pointer(self, tmp_path: Path) -> None:
        run = (
            '#include "s.h"\n'
            "struct Header { unsigned int magic; float scale; };\n"
            "void Local() {\n  unsigned int swapped = 0;\n  Swap(&swapped);\n}\n"
            "void Field(Header* header) {\n  Swap(&header->scale);\n}\n"
        )
        edges = _edges(tmp_path, {"s.h": _SCALARS, "run.cc": run})
        assert _callees(edges, "run.cc::Local") == {"Swap#1(unsigned_int*)"}
        assert _callees(edges, "run.cc::Field") == {"Swap#1(float*)"}

    def test_an_argument_that_fits_two_members_alike_picks_none(self, tmp_path: Path) -> None:
        run = '#include "s.h"\nint Other();\nvoid Run() { Digits(Other() + 1); }\n'
        edges = _edges(tmp_path, {"s.h": _SCALARS, "run.cc": run})
        assert _callees(edges, "run.cc::Run") - {"Other"} == set()

    def test_later_declarators_are_typed(self, tmp_path: Path) -> None:
        run = '#include "s.h"\nvoid Run() {\n  float a, b = 0, *c;\n  F(b);\n  Swap(c);\n}\n'
        edges = _edges(tmp_path, {"s.h": _SCALARS, "run.cc": run})
        assert _callees(edges, "run.cc::Run") == {"F#1(double)", "Swap#1(float*)"}

    def test_an_exact_spelling_beats_an_alias(self, tmp_path: Path) -> None:
        run = (
            "struct Vec3 { float x; };\n"
            "using Vec3Arg = const Vec3&;\n"
            "void Scale(float a);\nvoid Scale(Vec3Arg v);\n"
            "void Run(Vec3Arg v) { Scale(v); }\n"
        )
        edges = _edges(tmp_path, {"run.cc": run})
        assert _callees(edges, "run.cc::Run") == {"Scale#1(Vec3Arg)"}

    @pytest.mark.parametrize(
        ("shadow", "members"),
        [
            ("{ auto x = Other(); F(x); }", {"F#1(double)"}),
            ("auto g = [&](short x) { F(x); };", {"F#1(short)"}),
            ("auto [x, y] = Pair(); F(x);", set()),
        ],
    )
    def test_a_shadow_has_a_type_of_its_own(
        self, tmp_path: Path, shadow: str, members: set[str]
    ) -> None:
        run = f'#include "s.h"\ndouble Other();\nvoid Run(int x) {{\n  {shadow}\n}}\n'
        edges = _edges(tmp_path, {"s.h": _SCALARS, "run.cc": run})
        assert _callees(edges, "run.cc::Run") - {"Other"} == members

    def test_a_temporary_is_not_ranked_on_a_reference_it_may_not_bind(self, tmp_path: Path) -> None:
        # ``f(int&)`` cannot take ``1``; erased, it reads as ``f(const int&)``, which can.
        run = "void H(double a);\nvoid H(int& a);\nvoid Run() { H(1); }\n"
        edges = _edges(tmp_path, {"run.cc": run})
        assert _callees(edges, "run.cc::Run") == {"H#1(double)"}

    def test_an_alias_is_ranked_as_the_type_it_stands_for(self, tmp_path: Path) -> None:
        # Every declaration of ``uint`` spells ``unsigned int``, so it is that type.
        run = (
            "using uint = unsigned int;\n"
            "void G(float a);\nvoid G(unsigned int a);\n"
            "void Run(uint u) { G(u); }\n"
        )
        edges = _edges(tmp_path, {"run.cc": run})
        assert _callees(edges, "run.cc::Run") == {"G#1(unsigned_int)"}


_SHAPES = (
    "#pragma once\n"
    "class Vec3 { public: float x; };\n"
    "class DVec3 { public: double x; };\n"
    "class Box {\n"
    " public:\n"
    "  void Translate(const Vec3& v);\n"
    "  void Translate(const DVec3& v);\n"
    "  void Move();\n"
    "  void Visit(Box* other);\n"
    "  void Visit(const Box& other);\n"
    "  void Touch();\n"
    "  Vec3 mMin;\n"
    "};\n"
)


class TestClassArguments:
    def test_a_field_argument_picks_its_class(self, tmp_path: Path) -> None:
        box = (
            '#include "shapes.h"\n'
            "void Box::Translate(const Vec3& v) {}\n"
            "void Box::Translate(const DVec3& v) {}\n"
            "void Box::Move() {\n  DVec3 far;\n  Translate(mMin);\n  Translate(far);\n}\n"
        )
        edges = _edges(tmp_path, {"shapes.h": _SHAPES, "box.cc": box})
        assert _callees(edges, "box.cc::Box::Move") == {
            "Box::Translate#1(Vec3&)",
            "Box::Translate#1(DVec3&)",
        }

    def test_this_is_a_pointer_and_star_this_the_object(self, tmp_path: Path) -> None:
        box = (
            '#include "shapes.h"\n'
            "void Box::Visit(Box* other) {}\n"
            "void Box::Visit(const Box& other) {}\n"
            "void Box::Touch() {\n  Visit(*this);\n}\n"
            "void Box::Move() {\n  Visit(this);\n}\n"
        )
        edges = _edges(tmp_path, {"shapes.h": _SHAPES, "box.cc": box})
        assert _callees(edges, "box.cc::Box::Move") == {"Box::Visit#1(Box*)"}
        assert _callees(edges, "box.cc::Box::Touch") == {"Box::Visit#1(Box&)"}


class TestTemplatesAndReferences:
    def test_a_function_beats_a_template_on_an_exact_match(self, tmp_path: Path) -> None:
        stream = (
            "class Vec3 { public: float x; };\n"
            "class Stream {\n"
            " public:\n"
            "  template <class T> void Read(T& out) {}\n"
            "  void Read(Vec3& out) {}\n"
            "};\n"
            "void Load(Stream& s) {\n  Vec3 v;\n  int n = 0;\n  s.Read(v);\n  s.Read(n);\n}\n"
        )
        edges = _edges(tmp_path, {"stream.h": stream})
        assert _callees(edges, "stream.h::Load") == {
            "Stream::Read#1(Vec3&)",
            "Stream::Read#1(T&)",
        }

    def test_a_temporary_binds_the_rvalue_reference(self, tmp_path: Path) -> None:
        array = (
            "template <class T> class Array {\n"
            " public:\n"
            "  void push_back(const T& v) {}\n"
            "  void push_back(T&& v) {}\n"
            "};\n"
            "class Item {};\n"
            "void Fill(Array<Item>& items) {\n  Item kept;\n  items.push_back(kept);\n}\n"
            "void Grow(Array<Item>& items) {\n  items.push_back(Item{});\n}\n"
            "void Hand(Array<Item>& items, Item& item) {\n  items.push_back(std::move(item));\n}\n"
        )
        edges = _edges(tmp_path, {"array.h": array})
        assert _callees(edges, "array.h::Fill") == {"Array::push_back#1(T&)"}
        # ``Item{}`` is itself a construction of a class with no constructor.
        assert _callees(edges, "array.h::Grow") == {"Array::push_back#1(T&&)", "Item"}
        assert _callees(edges, "array.h::Hand") == {"Array::push_back#1(T&&)"}

    def test_a_call_that_returns_a_reference_takes_the_const_one(self, tmp_path: Path) -> None:
        array = (
            "template <class T> class Array {\n"
            " public:\n"
            "  void push_back(T&& v) {}\n"
            "  void push_back(const T& v) {}\n"
            "};\n"
            "class Item {};\n"
            "const Item& Kept();\n"
            "void Fill(Array<Item>& items) {\n  items.push_back(Kept());\n}\n"
        )
        edges = _edges(tmp_path, {"array.h": array})
        assert _callees(edges, "array.h::Fill") - {"Kept"} == {"Array::push_back#1(T&)"}


@pytest.mark.parametrize(
    ("literal", "expected"),
    [
        ("1", "int"),
        ("2u", "unsigned_int"),
        ("3l", "long"),
        ("4ull", "unsigned_long_long"),
        ("0x10", "int"),
        ("010", "int"),
        ("1e3", "double"),
        ("0x1e", "int"),
        ("2.0f", "float"),
        ("3000000000", None),
    ],
)
def test_number_literal_types(literal: str, expected: str | None) -> None:
    assert _cpp_number_type(literal) == expected


@pytest.mark.parametrize(
    ("call", "explicit"),
    [("f<int>(1)", True), ("s.f<long>(1)", True), ("ns::f<int>(1)", True), ("f(1)", False)],
)
def test_explicit_template_arguments_are_seen(call: str, explicit: bool) -> None:
    # Explicit template arguments choose the member, so argument types are not read.
    root = (
        Parser(Language(tree_sitter_cpp.language()))
        .parse(f"void g() {{ {call}; }}".encode())
        .root_node
    )
    stack, site = [root], None
    while stack and site is None:
        node = stack.pop()
        site = node if node.type == "call_expression" else None
        stack.extend(node.children)
    assert _cpp_explicit_template_call(site) is explicit


class TestBindingRules:
    @pytest.mark.parametrize(
        ("declarations", "caller", "member"),
        [
            # A pointer to const binds no pointer to non-const.
            ("void F(int* p);\nvoid F(bool b);\n", "void Run(const int* x) { F(x); }", "F#1(bool)"),
            # A converted value is a temporary: no ``int&``, but an ``int&&``.
            ("void F(int& r);\nvoid F(double d);\n", "void Run(short x) { F(x); }", "F#1(double)"),
            ("void F(double d);\nvoid F(int&& r);\n", "void Run(short x) { F(x); }", "F#1(int&&)"),
            # A literal binds ``const int&`` exactly, over a conversion to ``double&&``.
            ("void F(double&& r);\nvoid F(const int& r);\n", "void Run() { F(1); }", "F#1(int&)"),
            # A deduced ``T&`` takes no temporary.
            (
                "template <class T> void F(T& r) {}\nvoid F(double d);\n",
                "void Run() { F(1); }",
                "F#1(double)",
            ),
        ],
    )
    def test_binding(self, tmp_path: Path, declarations: str, caller: str, member: str) -> None:
        edges = _edges(tmp_path, {"run.cc": declarations + caller + "\n"})
        assert _callees(edges, "run.cc::Run") == {member}

    def test_a_product_in_a_call_declares_nothing(self, tmp_path: Path) -> None:
        run = (
            '#include "s.h"\nvoid G(int a);\n'
            "void Run() {\n  int x = 1, y = 2;\n  G(y * x);\n  F(x);\n}\n"
        )
        edges = _edges(tmp_path, {"s.h": _SCALARS, "run.cc": run})
        assert "F#1(int)" in _callees(edges, "run.cc::Run")

    def test_a_shift_is_no_va_list(self, tmp_path: Path) -> None:
        run = (
            "#include <stdarg.h>\n"
            "void E(const char* f, va_list ap);\nvoid E(const char* f, ...);\n"
            'void Run(int x) { E("%d", x << 1); }\n'
        )
        edges = _edges(tmp_path, {"run.cc": run})
        assert _callees(edges, "run.cc::Run") == {"E#2(char*,[])"}


@pytest.mark.parametrize(
    ("declarations", "caller", "member"),
    [
        # Deduction takes the argument's const along.
        (
            "template <class T> void F(T& r) {}\nvoid F(double d);\n",
            "void Run(const int x) { F(x); }",
            "F#1(T&)",
        ),
        (
            "template <class T> void F(T* p) {}\nvoid F(bool b);\n",
            "void Run(const int* p) { F(p); }",
            "F#1(T*)",
        ),
        # A reference to a const pointer binds an address.
        ("void F(int* const& p);\nvoid F(bool b);\n", "void Run(int x) { F(&x); }", "F#1(int*&)"),
    ],
)
def test_const_through_deduction_and_pointer_references(
    tmp_path: Path, declarations: str, caller: str, member: str
) -> None:
    edges = _edges(tmp_path, {"run.cc": declarations + caller + "\n"})
    assert {c.split("<")[0] for c in _callees(edges, "run.cc::Run")} == {member}
