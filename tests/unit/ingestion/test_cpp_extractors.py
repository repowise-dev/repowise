"""Unit tests for C++ heritage extraction.

Exercises the parser path end-to-end so we cover the same code paths as
production. Other C++ extractors (bindings, docstrings) follow the
``public_by_default`` shape and don't need parallel coverage here.
"""

from __future__ import annotations

from datetime import datetime

import pytest

from repowise.core.ingestion.models import FileInfo
from repowise.core.ingestion.parser import ASTParser


def _file(path: str = "Foo.cpp") -> FileInfo:
    return FileInfo(
        path=path,
        abs_path=f"/tmp/{path}",
        language="cpp",
        size_bytes=100,
        git_hash="",
        last_modified=datetime.now(),
        is_test=False,
        is_config=False,
        is_api_contract=False,
        is_entry_point=False,
    )


@pytest.fixture(scope="module")
def parser() -> ASTParser:
    return ASTParser()


class TestCppHeritage:
    def test_com_interface_classified_as_implements(self, parser: ASTParser) -> None:
        """``class X : public IFoo, public CBase`` → IFoo implements, CBase extends."""
        src = b"""\
class CShellExt : public IShellExtInit, public IContextMenu, public CBase {
};
"""
        result = parser.parse_file(_file(), src)
        rels = {(r.parent_name, r.kind) for r in result.heritage}
        assert ("IShellExtInit", "implements") in rels
        assert ("IContextMenu", "implements") in rels
        assert ("CBase", "extends") in rels

    def test_qualified_base_stripped_to_bare_name(self, parser: ASTParser) -> None:
        """``public ns::IFoo`` is classified by the bare name."""
        src = b"""\
class CFoo : public ns::IFooService {
};
"""
        result = parser.parse_file(_file(), src)
        rels = {(r.parent_name, r.kind) for r in result.heritage}
        assert ("IFooService", "implements") in rels

    def test_namespace_scope_function_is_public(self, parser: ASTParser) -> None:
        src = b"""\
namespace ns {
  void Helper(int x) { }
}
"""
        result = parser.parse_file(_file(), src)
        sym = next(s for s in result.symbols if s.name == "Helper")
        assert sym.visibility == "public"
        assert sym.is_exported_symbol is False

    def test_file_scope_static_function_is_private(self, parser: ASTParser) -> None:
        src = b"""\
static int Helper(int x) { return x; }
"""
        result = parser.parse_file(_file(), src)
        sym = next(s for s in result.symbols if s.name == "Helper")
        assert sym.visibility == "private"

    def test_anonymous_namespace_function_is_private(self, parser: ASTParser) -> None:
        src = b"""namespace {
  int Helper(int x) { return x; }
}
"""
        result = parser.parse_file(_file(), src)
        sym = next(s for s in result.symbols if s.name == "Helper")
        assert sym.visibility == "private"

    def test_class_method_private_by_default(self, parser: ASTParser) -> None:
        src = b"""\
class Foo {
  void Hidden(int x) { }
public:
  void Visible(int x) { }
};
"""
        result = parser.parse_file(_file(), src)
        by_name = {s.name: s for s in result.symbols}
        assert by_name["Hidden"].visibility == "private"
        assert by_name["Visible"].visibility == "public"

    def test_struct_method_public_by_default(self, parser: ASTParser) -> None:
        src = b"""\
struct Foo {
  void Visible(int x) { }
private:
  void Hidden(int x) { }
};
"""
        result = parser.parse_file(_file(), src)
        by_name = {s.name: s for s in result.symbols}
        assert by_name["Visible"].visibility == "public"
        assert by_name["Hidden"].visibility == "private"

    def test_qualified_definition_binds_to_class(self, parser: ASTParser) -> None:
        """``void Foo::method() { … }`` extracts as a method with parent=Foo."""
        src = b"""\
void Foo::DoOne(int x) { }
void NS::Bar::DoTwo(int y) { }
void Free() { }
"""
        result = parser.parse_file(_file(), src)
        by_name = {s.name: s for s in result.symbols}
        assert by_name["DoOne"].kind == "method"
        assert by_name["DoOne"].parent_name == "Foo"
        assert by_name["DoTwo"].kind == "method"
        # Two-level NS::Bar::DoTwo → parent is the innermost qualifier, Bar.
        assert by_name["DoTwo"].parent_name == "Bar"
        # Free function unaffected.
        assert by_name["Free"].kind == "function"
        assert by_name["Free"].parent_name is None

    @pytest.mark.parametrize("namespaces", ["", "a::", "a::b::", "a::b::c::"])
    @pytest.mark.parametrize(
        ("definition", "name"),
        [
            ("void {}recv() {{ }}", "recv"),
            ("int* {}pointer() {{ return nullptr; }}", "pointer"),
            ("char** {}lines() {{ return nullptr; }}", "lines"),
            ("int& {}reference() {{ static int v; return v; }}", "reference"),
            ("int*& {}slot() {{ static int* p; return p; }}", "slot"),
            ("int*&& {}moved() {{ return nullptr; }}", "moved"),
            ("{}~Client() {{ }}", "~Client"),
            ("bool {}operator==(const Client&) {{ return true; }}", "operator=="),
            ("Client& {}operator=(const Client&) {{ return *this; }}", "operator="),
            ("Client* {}operator->() {{ return this; }}", "operator->"),
        ],
    )
    def test_definition_binds_to_innermost_qualifier(
        self, parser: ASTParser, definition: str, name: str, namespaces: str
    ) -> None:
        src = definition.format(f"{namespaces}Client::").encode()
        symbols = parser.parse_file(_file(), src).symbols
        assert [(s.name, s.parent_name, s.kind) for s in symbols] == [(name, "Client", "method")]

    def test_call_in_deeply_qualified_definition_has_its_caller(self, parser: ASTParser) -> None:
        src = b"void helper() { }\nvoid app::core::Outer::Inner::run() { helper(); }\n"
        result = parser.parse_file(_file(), src)
        run = next(s for s in result.symbols if s.name == "run")
        assert [c.caller_symbol_id for c in result.calls if c.target_name == "helper"] == [run.id]

    def test_qualified_definition_after_multibyte_text_binds_to_class(
        self, parser: ASTParser
    ) -> None:
        src = """\
// Author: 李
void Foo::DoWork() { }
""".encode()
        result = parser.parse_file(_file(), src)
        sym = next(s for s in result.symbols if s.name == "DoWork")
        assert sym.kind == "method"
        assert sym.parent_name == "Foo"

    def test_dllexport_marks_exported_symbol(self, parser: ASTParser) -> None:
        src = b"""\
extern "C" __declspec(dllexport) HRESULT DllRegisterServer(void) { return 0; }
"""
        result = parser.parse_file(_file(), src)
        sym = next(s for s in result.symbols if s.name == "DllRegisterServer")
        assert sym.visibility == "public"
        assert sym.is_exported_symbol is True

    def test_dllexport_after_multibyte_text_marks_exported_symbol(self, parser: ASTParser) -> None:
        src = """\
// Author: 李
extern "C" __declspec(dllexport) HRESULT DllRegisterServer(void) { return 0; }
""".encode()
        result = parser.parse_file(_file(), src)
        sym = next(s for s in result.symbols if s.name == "DllRegisterServer")
        assert sym.visibility == "public"
        assert sym.is_exported_symbol is True

    def test_two_letter_i_prefix_not_misclassified(self, parser: ASTParser) -> None:
        """``IO`` / ``ID`` etc. aren't COM interfaces — must stay extends."""
        src = b"""\
class StreamWrapper : public IO {
};
"""
        result = parser.parse_file(_file(), src)
        rels = {(r.parent_name, r.kind) for r in result.heritage}
        assert ("IO", "extends") in rels
        assert ("IO", "implements") not in rels

    def test_variadic_base_pack_emits_edge(self, parser: ASTParser) -> None:
        """``class C : public Bases...`` — trailing ``...`` stripped, edge emitted."""
        src = b"""\
template<typename... Bases>
class Combined : public Bases... {};
"""
        result = parser.parse_file(_file(), src)
        rels = {(r.child_name, r.parent_name) for r in result.heritage}
        assert ("Combined", "Bases") in rels


class TestCppPhase2Captures:
    """Symbol-graph hardening (Phase 2): new tree-sitter captures."""

    @pytest.mark.parametrize("returned", ["int*", "int**", "int&", "int*&", "int*&&"])
    def test_declaration_returning_a_pointer_or_reference(
        self, parser: ASTParser, returned: str
    ) -> None:
        symbols = parser.parse_file(_file(), f"{returned} slot(int i);".encode()).symbols
        assert [(s.name, s.kind) for s in symbols] == [("slot", "function")]

    @pytest.mark.parametrize("returned", ["int*", "int**", "int&", "int*&", "int*&&"])
    def test_member_declaration_returning_a_pointer_or_reference(
        self, parser: ASTParser, returned: str
    ) -> None:
        source = f"struct C {{ {returned} slot(int i); }};".encode()
        symbols = parser.parse_file(_file("a.hpp"), source).symbols
        assert [(s.name, s.kind, s.parent_name) for s in symbols] == [
            ("C", "struct", None),
            ("slot", "method", "C"),
        ]

    def test_a_macro_that_wraps_the_name_is_not_the_function(self, parser: ASTParser) -> None:
        """``void *ALLOC_FN(Allocate)(size_t n) {}`` defines no ``ALLOC_FN``."""
        src = b"void *ALLOC_FN(Allocate)(size_t n) { return get(n); }"
        assert parser.parse_file(_file(), src).symbols == []

    def test_destructor_declaration_extracted(self, parser: ASTParser) -> None:
        """``~Foo();`` in a class body lands as a symbol named ``~Foo``."""
        src = b"""\
class Foo {
public:
  ~Foo();
};
"""
        result = parser.parse_file(_file(), src)
        names = {s.name for s in result.symbols}
        assert "~Foo" in names

    def test_destructor_definition_qualified(self, parser: ASTParser) -> None:
        """``Foo::~Foo() {}`` out-of-class definition lands too."""
        src = b"""\
class Foo {};
Foo::~Foo() {}
"""
        result = parser.parse_file(_file(), src)
        dtors = [s for s in result.symbols if s.name == "~Foo"]
        assert dtors, "expected at least one ~Foo definition symbol"

    def test_alias_declaration_extracted(self, parser: ASTParser) -> None:
        """``using StringMap = std::map<std::string, int>;`` → type_alias."""
        src = b"""\
#include <map>
#include <string>
using StringMap = std::map<std::string, int>;
"""
        result = parser.parse_file(_file(), src)
        by_name = {s.name: s for s in result.symbols}
        assert "StringMap" in by_name
        assert by_name["StringMap"].kind == "type_alias"

    def test_template_argument_type_captured_as_ref(self, parser: ASTParser) -> None:
        """``std::vector<Widget>`` in a param type captures ``Widget``."""
        src = b"""\
#include <vector>
class Widget;
void Consume(const std::vector<Widget>& xs);
"""
        result = parser.parse_file(_file(), src)
        ref_names = {r.type_name for r in result.type_refs}
        assert "Widget" in ref_names


class TestInPlaceOperatorsAndLocalClasses:
    """Operators, destructors and a function's local classes defined in place are symbols."""

    def test_in_class_operators_and_destructor_are_methods(self, parser: ASTParser) -> None:
        src = b"""\
struct S {
  bool operator()(int x) const { return x > 0; }
  S& operator=(const S& o) { return *this; }
  S* operator->() { return this; }
  ~S() {}
  operator bool() const { return true; }
  friend bool operator==(S a, S b) { return true; }
};
int operator*(S a, S b) { return 1; }
"""
        result = parser.parse_file(_file(), src)
        by_id = {s.id: s for s in result.symbols}
        for member, line in [
            ("operator()", 2),
            ("operator=", 3),
            ("operator->", 4),
            ("~S", 5),
            ("operator bool", 6),
            ("operator==", 7),
        ]:
            symbol = by_id[f"Foo.cpp::S::{member}"]
            assert (symbol.kind, symbol.start_line, symbol.parent_name) == ("method", line, "S")
        assert by_id["Foo.cpp::operator*"].kind == "function"

    def test_a_local_class_is_named_under_its_function(self, parser: ASTParser) -> None:
        src = b"""\
struct bytes { int n; };
struct Plan { void Compute(); };
void Plan::Compute() {
  struct bytes {
    void Visit(int e) {}
  };
}
"""
        result = parser.parse_file(_file(), src)
        by_id = {s.id: s for s in result.symbols}
        assert by_id["Foo.cpp::bytes"].start_line == 1
        assert by_id["Foo.cpp::Plan::Compute::bytes"].start_line == 4
        visit = by_id["Foo.cpp::Plan::Compute::bytes::Visit"]
        assert (visit.kind, visit.parent_name) == ("method", "Plan::Compute::bytes")

    def test_a_class_nested_in_a_local_class_stays_under_the_function(
        self, parser: ASTParser
    ) -> None:
        src = b"""\
int ff() {
  struct L {
    struct In { void n() {} };
  };
  return 0;
}
"""
        result = parser.parse_file(_file(), src)
        assert {s.id: s.parent_name for s in result.symbols if s.name in ("In", "n")} == {
            "Foo.cpp::ff::L::In": "ff::L",
            "Foo.cpp::ff::L::In::n": "ff::L::In",
        }

    def test_a_function_local_prototype_stays_out(self, parser: ASTParser) -> None:
        src = b"void f() {\n  void helper(int);\n  helper(1);\n}\n"
        result = parser.parse_file(_file(), src)
        assert [s.name for s in result.symbols] == ["f"]
