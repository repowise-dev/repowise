"""Members of same-named classes nested in different classes get their own ids."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder
from repowise.core.ingestion.models import FileInfo, Symbol
from repowise.core.ingestion.nested_identity import (
    members_of_shared_names,
    owners_by_id,
    owning_type_id,
)

_PARSER = ASTParser()


def _symbols(path: str, language: str, source: str) -> list[Symbol]:
    info = FileInfo(
        path=path,
        abs_path=path,
        language=language,  # type: ignore[arg-type]
        size_bytes=len(source),
        git_hash="",
        last_modified=datetime(2026, 1, 1),
        is_test=False,
        is_config=False,
        is_api_contract=False,
        is_entry_point=False,
    )
    return _PARSER.parse_file(info, source.encode()).symbols


def _ids(path: str, language: str, source: str) -> list[str]:
    return [s.id.partition("::")[2] for s in _symbols(path, language, source)]


#: One class nesting an ``Inner`` that declares ``run``.
_NESTED = {
    "csharp": (
        "F.cs",
        "class First {\n  class Inner { public void run() { }\n }\n}\n",
    ),
    "java": ("F.java", "class First {\n  static class Inner {\n    void run() { }\n  }\n}\n"),
    "kotlin": ("F.kt", "class First {\n  class Inner {\n    fun run() { }\n  }\n}\n"),
    "scala": ("F.scala", "class First {\n  class Inner {\n    def run(): Int = 1\n  }\n}\n"),
    "swift": ("F.swift", "class First {\n  class Inner {\n    func run() { }\n  }\n}\n"),
    "python": ("f.py", "class First:\n    class Inner:\n        def run(self): ...\n\n"),
    "ruby": ("f.rb", "class First\n  class Inner\n    def run\n    end\n  end\nend\n"),
    "cpp": ("f.cpp", "struct First {\n  struct Inner {\n    int run() { return 1; }\n  };\n};\n"),
    "rust": (
        "f.rs",
        "mod First {\n  struct Inner;\n  impl Inner {\n    fn run() { }\n  }\n}\n",
    ),
}


@pytest.mark.parametrize("language", _NESTED)
def test_colliding_members_take_the_id_of_their_class(language: str) -> None:
    path, first = _NESTED[language]
    second = first.replace("First", "Second")
    alone = _ids(path, language, first)
    both = _ids(path, language, first + second)

    assert "Inner::run" in alone
    assert {"First::Inner::run", "Second::Inner::run"} <= set(both)
    assert "Inner::run" not in both
    # Nothing else moved, and what the name says of the member did not either.
    assert set(alone) - {"Inner::run"} <= set(both)
    members = [s for s in _symbols(path, language, first + second) if s.name == "run"]
    assert {s.parent_name for s in members} == {"Inner"}


def test_only_the_colliding_members_change() -> None:
    source = (
        "class First { class Inner { int Same; int Mine; } }\n"
        "class Second { class Inner { int Same; int Yours; } }\n"
    )
    ids = _ids("F.cs", "csharp", source.replace("; ", ";\n"))
    assert {"First::Inner::Same", "Second::Inner::Same", "Inner::Mine", "Inner::Yours"} <= set(ids)


def test_a_top_level_class_keeps_the_short_ids() -> None:
    source = "class Inner {\n void Run() { }\n}\nclass First {\n class Inner {\n  void Run() { }\n }\n}\n"
    assert {"Inner::Run", "First::Inner::Run"} <= set(_ids("F.cs", "csharp", source))


def test_classes_nested_alike_go_one_class_further_out() -> None:
    def nest(outer: str) -> str:
        return f"class {outer} {{\n class B {{\n  class C {{\n   void Run() {{ }}\n  }}\n }}\n}}\n"

    ids = set(_ids("F.cs", "csharp", nest("A") + nest("D")))
    assert {"A::B::C", "D::B::C", "A::B::C::Run", "D::B::C::Run", "A::B", "D::B"} <= ids
    assert not {"B::C", "C::Run"} & ids


def test_overloads_are_counted_within_one_class() -> None:
    source = (
        "class First {\n class Inner {\n  void Run() { }\n  void Run(int a) { }\n }\n}\n"
        "class Second {\n class Inner {\n  void Run(string s) { }\n }\n}\n"
    )
    ids = set(_ids("F.cs", "csharp", source))
    assert {"First::Inner::Run#0", "First::Inner::Run#1", "Second::Inner::Run"} <= ids


def test_an_arity_that_tells_two_classes_apart_is_enough() -> None:
    source = (
        "class First {\n class Inner { }\n class Inner<T> {\n  void Run() { }\n }\n}\n"
        "class Second {\n class Inner {\n  void Run() { }\n }\n}\n"
    )
    ids = set(_ids("F.cs", "csharp", source))
    assert {"First::Inner`1", "Inner`1::Run", "Inner::Run"} <= ids


def test_what_a_method_holds_moves_with_it() -> None:
    java = (
        "class {0} {{\n static class Inner {{\n  Runnable make() {{\n   return new Runnable() {{\n"
        "    public void run() {{ }}\n    void {1}() {{ }}\n   }};\n  }}\n }}\n}}\n"
    )
    ids = set(_ids("F.java", "java", java.format("First", "a") + java.format("Second", "b")))
    held = "Inner::make::Runnable"
    assert {f"First::{held}::run", f"First::{held}::a", f"Second::{held}::b"} <= ids

    python = (
        "class {0}:\n    class Inner:\n        def make(self):\n            def {1}():\n"
        "                return 1\n            return {1}\n\n"
    )
    ids = set(_ids("f.py", "python", python.format("First", "a") + python.format("Second", "b")))
    assert {"First::Inner::make::a", "Second::Inner::make::b"} <= ids


def test_the_parts_of_one_class_stay_one() -> None:
    source = (
        "partial class First {\n partial class Inner {\n  partial void Run();\n }\n}\n"
        "partial class First {\n partial class Inner {\n  partial void Run() { }\n }\n}\n"
    )
    assert _ids("F.cs", "csharp", source).count("Inner::Run") == 2


def test_a_body_outside_its_class_keeps_its_declaration() -> None:
    source = (
        "struct A {\n struct I {\n  void f();\n };\n};\nstruct B {\n struct I {\n  void f();\n };\n};\n"
        "void A::I::f() { }\nvoid B::I::f() { }\n"
    )
    assert _ids("f.cpp", "cpp", source).count("I::f") == 4


def test_an_owner_is_read_off_the_lines_where_the_id_does_not_say_it() -> None:
    source = (
        "class First {\n class Inner {\n  void Mine() { }\n }\n}\n"
        "class Second {\n class Inner {\n  void Yours() { }\n }\n}\n"
    )
    rows = dict(members_of_shared_names(_symbols("F.cs", "csharp", source)))
    assert rows["F.cs::Inner::Mine"] == "F.cs::First::Inner"
    assert rows["F.cs::Inner::Yours"] == "F.cs::Second::Inner"
    assert members_of_shared_names(_symbols("F.cs", "csharp", source[: len(source) // 2])) == ()


def test_owning_type_id() -> None:
    assert owning_type_id("f::Outer::Inner::m", "Inner") == "f::Outer::Inner"
    assert owning_type_id("f::Inner::m", "Inner") == "f::Inner"
    assert owning_type_id("f::Op::PLUS::apply", "Op") == "f::Op"


def _graph(root: Path, files: dict[str, str]):
    for name, text in files.items():
        (root / name).write_text(text, encoding="utf-8")
    builder = GraphBuilder(repo_path=root)
    for info in FileTraverser(root).traverse():
        builder.add_file(_PARSER.parse_file(info, Path(info.abs_path).read_bytes()))
    return builder.build()


def _edges(graph, kind: str) -> set[tuple[str, str]]:
    return {(a, b) for a, b, d in graph.edges(data=True) if d.get("edge_type") == kind}


def test_a_class_is_linked_to_its_own_members(tmp_path: Path) -> None:
    source = (
        "class Inner {\n void Run() { }\n}\n"
        "class First {\n class Inner {\n  void Run() { }\n  void Mine() { }\n }\n}\n"
    )
    edges = _edges(_graph(tmp_path, {"F.cs": source}), "has_method")
    assert edges == {
        ("F.cs::Inner", "F.cs::Inner::Run"),
        ("F.cs::First::Inner", "F.cs::First::Inner::Run"),
        ("F.cs::First::Inner", "F.cs::Inner::Mine"),
    }


_CALLS = {
    "F.java": (
        "class {0} {{\n static class Inner {{\n  void go() {{ }}\n  void {1}() {{ go(); }}\n }}\n"
        " void use(Inner i) {{ i.go(); }}\n}}\n"
    ),
    "F.kt": (
        "class {0} {{\n class Inner {{\n  fun go() {{ }}\n  fun {1}() {{ go() }}\n }}\n"
        " fun use(i: Inner) {{ i.go() }}\n}}\n"
    ),
    "F.cs": (
        "class {0} {{\n class Inner {{\n  public void go() {{ }}\n  void {1}() {{ go(); }}\n }}\n"
        " void use(Inner i) {{ i.go(); }}\n}}\n"
    ),
    "f.py": (
        "class {0}:\n    class Inner:\n        def go(self): ...\n"
        "        def {1}(self):\n            self.go()\n\n"
    ),
}


@pytest.mark.parametrize("path", _CALLS)
def test_calls_reach_the_member_of_the_class_around_them(tmp_path: Path, path: str) -> None:
    source = _CALLS[path].format("First", "mine") + _CALLS[path].format("Second", "yours")
    calls = _edges(_graph(tmp_path, {path: source}), "calls")
    want = {
        (f"{path}::Inner::mine", f"{path}::First::Inner::go"),
        (f"{path}::Inner::yours", f"{path}::Second::Inner::go"),
    }
    if path != "f.py":
        want |= {
            (f"{path}::{outer}::use", f"{path}::{outer}::Inner::go")
            for outer in ("First", "Second")
        }
    assert calls == want


_CONSTRUCTIONS = {
    "f.h": "struct {0} {{\n int go(int s) {{\n  auto p = new Impl(s);\n  return 1;\n }}\n"
    " struct Impl {{\n  Impl(int s) {{ }}\n }};\n}};\n",
    "F.java": "class {0} {{\n Object go(int s) {{\n  return new Impl(s);\n }}\n"
    " static class Impl {{\n  Impl(int s) {{ }}\n }}\n}}\n",
    "F.cs": "class {0} {{\n object go(int s) {{\n  return new Impl(s);\n }}\n"
    " class Impl {{\n  public Impl(int s) {{ }}\n }}\n}}\n",
}


@pytest.mark.parametrize("path", _CONSTRUCTIONS)
def test_a_construction_reaches_the_class_nested_around_it(tmp_path: Path, path: str) -> None:
    outers = ("First", "Second", "Third")
    source = "".join(_CONSTRUCTIONS[path].format(outer) for outer in outers)
    calls = _edges(_graph(tmp_path, {path: source}), "calls")
    assert calls == {(f"{path}::{o}::go", f"{path}::{o}::Impl::Impl") for o in outers}


def test_a_construction_two_classes_deep_reaches_the_class_around_it(tmp_path: Path) -> None:
    """``Impl::State`` keeps its short id though ``First::Impl`` around it has a long one."""
    source = (
        "class First {\n class Impl {\n  Impl() { new State(); }\n"
        "  class State {\n   State() { }\n  }\n }\n}\n"
        "class Second {\n class Impl {\n  Impl() { }\n }\n"
        " class State {\n  State() { }\n }\n}\n"
    )
    calls = _edges(_graph(tmp_path, {"F.java": source}), "calls")
    assert {(a.partition("::")[2], b.partition("::")[2]) for a, b in calls} == {
        ("First::Impl::Impl", "Impl::State::State")
    }


def test_a_python_method_sees_neither_a_local_nor_a_nested_namesake(tmp_path: Path) -> None:
    source = (
        "class C:\n    def __init__(self): ...\n\n\nclass T:\n"
        "    class C:\n        def __init__(self): ...\n\n"
        "    def use(self):\n        C()\n\n"
        "    def make(self):\n        class C:\n            def __init__(self): ...\n"
    )
    calls = _edges(_graph(tmp_path, {"t.py": source}), "calls")
    assert {b for a, b in calls if a == "t.py::T::use"} <= {"t.py::C", "t.py::C::__init__"}
    assert calls


@pytest.mark.parametrize("second", ["g", "f"], ids=["one declares it", "both declare it"])
def test_a_body_outside_a_namesake_is_still_reached(tmp_path: Path, second: str) -> None:
    source = (
        "struct A {\n struct Inner {\n  void f();\n };\n"
        " void go(Inner x) {\n  x.f();\n }\n};\n"
        f"struct B {{\n struct Inner {{\n  void {second}();\n }};\n}};\n"
        "void A::Inner::f() { }\n"
    )
    graph = _graph(tmp_path, {"f.cpp": source})
    assert ("f.cpp::A::go", "f.cpp::Inner::f") in _edges(graph, "calls")
    if second == "g":
        assert ("f.cpp::A::Inner", "f.cpp::Inner::f") in _edges(graph, "has_method")


def test_a_namesake_does_not_answer_for_the_other(tmp_path: Path) -> None:
    source = (
        "class A {\n static class Inner { }\n void go(Inner x) {\n  x.f();\n }\n}\n"
        "class B {\n static class Inner {\n  void f() { }\n }\n}\n"
    )
    assert _edges(_graph(tmp_path, {"F.java": source}), "calls") == set()


def _owners(path: str, language: str, source: str) -> dict[str, str]:
    def local(symbol_id: str) -> str:
        return symbol_id.partition("::")[2]

    found = owners_by_id(_symbols(path, language, source))
    return {local(member): local(owner) for member, owner in found.items()}


@pytest.mark.parametrize("language", _NESTED)
def test_a_member_of_a_nested_class_has_that_class_as_owner(language: str) -> None:
    path, source = _NESTED[language]
    owners = _owners(path, language, source)
    assert owners["Inner::run"] == "First::Inner"
    both = _owners(path, language, source + source.replace("First", "Second"))
    assert both["First::Inner::run"] == "First::Inner"
    assert both["Second::Inner::run"] == "Second::Inner"


def test_a_csharp_member_in_a_namespace_block_has_an_owner() -> None:
    source = (
        "namespace X.Y {\n class Foo {\n  void Run() { }\n  class In {\n   void Go() { }\n  }\n }\n}\n"
        "namespace Foo {\n class Foo<T> {\n  void Own() { }\n }\n}\n"
    )
    owners = _owners("F.cs", "csharp", source)
    assert owners["Foo::Run"] == "X.Y::Foo"
    assert owners["In::Go"] == "Foo::In"
    assert owners["Foo::Own"] == "Foo::Foo"
    assert owners["X.Y::Foo"] == "X.Y"


def test_a_type_on_the_lines_of_its_namesake_namespace_is_the_owner() -> None:
    assert (
        _owners("F.cs", "csharp", "namespace X { class X { void Run() { } } }")["X::Run"] == "X::X"
    )


def test_the_parts_of_one_class_own_what_each_declares() -> None:
    part = " partial class P {{\n  void {0}() {{ }}\n }}\n"
    source = "namespace X {\n" + part.format("A") + part.format("B") + "}\n"
    owners = _owners("F.cs", "csharp", source)
    assert owners["P::A"] == owners["P::B"] == "X::P"

    reopened = "module M\n  class C\n    def a; end\n  end\n  class C\n    def b; end\n  end\nend\n"
    owners = _owners("f.rb", "ruby", reopened)
    assert owners["C::a"] == owners["C::b"] == "M::C"


@pytest.mark.parametrize(
    ("path", "language", "source", "member", "owner"),
    [
        ("f.go", "go", "package p\nfunc (t *T) Run() {}\ntype T struct{}\n", "T::Run", "T"),
        ("f.rs", "rust", "struct T;\nimpl T {\n fn run() { }\n}\n", "T::run", "T"),
        ("f.rs", "rust", "struct T;\nmod m {\n impl T {\n  fn run() { }\n }\n}\n", "T::run", "T"),
        ("f.swift", "swift", "class T {\n}\nextension T {\n func run() { }\n}\n", "T::run", "T"),
        ("f.cpp", "cpp", "struct T { void run(); };\nvoid T::run() { }\n", "T::run", "T"),
        (
            "f.cpp",
            "cpp",
            "struct A {\n struct In;\n};\nstruct A::In {\n void run() { }\n};\n",
            "A::In::run",
            "A::In",
        ),
    ],
)
def test_a_member_written_outside_its_type_is_owned_by_name(
    path: str, language: str, source: str, member: str, owner: str
) -> None:
    assert _owners(path, language, source)[member] == owner


def test_a_cpp_body_belongs_to_the_class_that_declares_it() -> None:
    source = (
        "struct Inner {\n void f();\n void h();\n};\n"
        "template <class T> struct First {\n struct Inner {\n  void g();\n };\n};\n"
        "template <class T>\nvoid First<T>::Inner::g() { }\nvoid Inner::h() { }\n"
    )
    owners = _owners("f.cpp", "cpp", source)
    assert owners["Inner::g"] == "First::Inner"
    assert owners["Inner::h"] == "Inner"


def test_a_block_for_a_type_of_another_file_keeps_its_members() -> None:
    # The impl does not mean the namesake in the module, which it cannot see.
    rust = "use other::T;\nimpl T {\n fn run() { }\n}\nmod tests {\n struct T;\n}\n"
    assert _owners("f.rs", "rust", rust)["T::run"] == "T"
    swift = "class O {\n class T {\n }\n}\nextension T {\n func run() { }\n}\n"
    assert _owners("f.swift", "swift", swift)["T::run"] == "T"


def test_a_member_of_a_configured_type_has_the_variant_its_impl_is_for() -> None:
    def variant(name: str) -> str:
        return f"{name}! {{\n struct T {{ }}\n impl T {{\n  fn {name}(&self) {{ }}\n }}\n}}\n"

    owners = _owners("f.rs", "rust", variant("cfg_a") + variant("cfg_b"))
    assert owners["T::cfg_a"] == "T#cfg(cfg_a!)"
    assert owners["T::cfg_b"] == "T#cfg(cfg_b!)"


def test_an_impl_apart_from_a_configured_type_keeps_its_dispatch(tmp_path: Path) -> None:
    source = (
        "trait Run {\n fn run(&self);\n}\ncfg_a! {\n struct T { }\n}\n"
        "impl Run for T {\n fn run(&self) { }\n}\n"
    )
    graph = _graph(tmp_path, {"f.rs": source})
    assert _edges(graph, "dispatches_to") == {("f.rs::Run::run", "f.rs::T::run")}


def test_an_impl_in_a_module_of_its_type_s_name() -> None:
    source = "mod t {\n struct t;\n impl t {\n  fn run() { }\n }\n}\n"
    assert _owners("f.rs", "rust", source)["t::run"] == "t::t"
    # The type is in another module, or another file: the impl stands for it.
    elsewhere = "mod t {\n pub mod inner {\n  pub struct t;\n }\n impl inner::t {\n  fn run() { }\n }\n}\n"
    assert _owners("f.rs", "rust", elsewhere)["t::run"] == "t::t"
    imported = "mod u {\n use x::u;\n impl u {\n  fn run() { }\n }\n}\n"
    assert _owners("f.rs", "rust", imported)["u::run"] == "u::u"


@pytest.mark.parametrize("first", ["class A {{ static {} }}", "{}"], ids=["both nested", "one nested"])
def test_two_types_on_one_line_are_not_told_apart(first: str) -> None:
    first = first.format("class I { void f() {} }")
    source = f"{first} class B {{ static class I {{ void g() {{}} }} }}\n"
    assert not {"I::f", "I::g"} & set(_owners("F.java", "java", source))


def test_an_unclear_owner_is_none() -> None:
    two = (
        "struct A {\n struct I {\n  void f();\n };\n};\nstruct B {\n struct I {\n  void f();\n };\n};\n"
        "void A::I::f() { }\nvoid B::I::f() { }\n"
    )
    assert "I::f" not in _owners("f.cpp", "cpp", two)


def test_the_members_of_an_anonymous_class_are_not_the_outer_ones() -> None:
    source = (
        "class A {\n static class Task {\n"
        "  Runnable r = new Runnable() {\n   public void run() { }\n  };\n  void own() { }\n }\n}\n"
    )
    owners = _owners("F.java", "java", source)
    assert owners["Task::own"] == "A::Task"
    assert not [m for m in owners if m.endswith("::run")]


def test_a_kotlin_extension_belongs_to_the_class_it_is_written_in() -> None:
    source = "class A {\n  class In {\n    fun String.shout() { }\n  }\n}\nfun A.In.wide() { }\n"
    owners = _owners("f.kt", "kotlin", source)
    assert owners == {"A::In": "A", "In::shout": "A::In"}


def test_an_interface_in_a_namespace_block_dispatches(tmp_path: Path) -> None:
    source = (
        "namespace X {\n interface IJob {\n  void Run();\n }\n"
        " class Job : IJob {\n  public void Run() { }\n }\n}\n"
    )
    graph = _graph(tmp_path, {"F.cs": source})
    assert _edges(graph, "dispatches_to") == {("F.cs::IJob::Run", "F.cs::Job::Run")}
