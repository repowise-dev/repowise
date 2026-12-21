"""``new X { .. }`` and ``new Outer.Inner()`` give the constructed type an edge (#6617).

The C# constructor pattern needed an argument list and a plain or generic type
name, so a construction through an object initializer alone, or of a qualified
type, produced no call site and the type no inbound edge from it.
"""

from __future__ import annotations

from pathlib import Path

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder

TYPES = """\
namespace A;
public class X
{
    public int V;
    public X() { }
    public X(int v) { V = v; }
}
public class Plain
{
    public int V;
}
public class Outer
{
    public class Inner { }
}
"""


def _calls_from_m(tmp_path: Path, body: str) -> set[str]:
    """Callees of every call edge ``C.M`` gets when its body is *body*."""
    caller = f"namespace A;\nclass C\n{{\n    void M()\n    {{\n        {body}\n    }}\n}}\n"
    for rel, text in {"X.cs": TYPES, "C.cs": caller}.items():
        (tmp_path / rel).write_text(text, encoding="utf-8")
    parser = ASTParser()
    builder = GraphBuilder(repo_path=tmp_path)
    for fi in FileTraverser(tmp_path).traverse():
        builder.add_file(parser.parse_file(fi, Path(fi.abs_path).read_bytes()))
    graph = builder.build()
    return {
        callee
        for _, callee, data in graph.out_edges("C.cs::C::M", data=True)
        if data.get("edge_type") == "calls"
    }


def test_an_initializer_runs_the_parameterless_constructor(tmp_path: Path) -> None:
    assert _calls_from_m(tmp_path, "var a = new X { V = 1 };") == {"X.cs::X::X#0"}


def test_an_argument_list_still_picks_its_overload(tmp_path: Path) -> None:
    assert _calls_from_m(tmp_path, "var a = new X(1);") == {"X.cs::X::X#1"}


def test_an_initializer_on_a_type_with_no_constructor_reaches_the_type(tmp_path: Path) -> None:
    assert _calls_from_m(tmp_path, "var b = new Plain { V = 2 };") == {"X.cs::Plain"}


def test_a_qualified_type_reaches_the_nested_type(tmp_path: Path) -> None:
    assert _calls_from_m(tmp_path, "var c = new Outer.Inner();") == {"X.cs::Outer::Inner"}


def test_a_qualified_type_with_an_initializer_reaches_the_nested_type(tmp_path: Path) -> None:
    assert _calls_from_m(tmp_path, "var d = new Outer.Inner { };") == {"X.cs::Outer::Inner"}


def test_target_typed_new_is_not_guessed(tmp_path: Path) -> None:
    assert _calls_from_m(tmp_path, "X e = new();") == set()


NESTED = """\
namespace A;
public class First
{
    public class Inner { public Inner() { } }
    public class Seeder
    {
        public void Seed() { var a = new Inner { }; }
    }
    public void Make() { var b = new Inner(); }
}
public class Second
{
    public class Inner { public Inner() { } }
    public class Seeder
    {
        public void Seed() { var c = new Inner { }; }
    }
}
public class Shared { }
public class Third
{
    public void Make()
    {
        var d = new Shared();
        var e = new Inner();
    }
}
"""


def _edges(tmp_path: Path, source: str) -> dict[tuple[str, str], list[int]]:
    """``{(caller, callee): call lines}`` over every call edge of one file."""
    (tmp_path / "N.cs").write_text(source, encoding="utf-8")
    parser = ASTParser()
    builder = GraphBuilder(repo_path=tmp_path)
    for fi in FileTraverser(tmp_path).traverse():
        builder.add_file(parser.parse_file(fi, Path(fi.abs_path).read_bytes()))
    graph = builder.build()
    return {
        (caller, callee): sorted(data.get("call_lines") or [])
        for caller, callee, data in graph.edges(data=True)
        if data.get("edge_type") == "calls"
    }


def test_a_nested_type_is_found_through_the_types_around_the_site(tmp_path: Path) -> None:
    # Both ``Seeder`` classes give ``Seed`` one id, so its edges carry both sites:
    # each lands on the ``Inner`` its own enclosing class declares. The two
    # ``Inner`` constructors share one ``Inner::Inner`` id, so the edge stops at
    # the type.
    edges = _edges(tmp_path, NESTED)
    assert edges[("N.cs::Seeder::Seed", "N.cs::First::Inner")] == [7]
    assert edges[("N.cs::Seeder::Seed", "N.cs::Second::Inner")] == [16]
    assert edges[("N.cs::First::Make", "N.cs::First::Inner")] == [9]


def test_a_top_level_type_is_found_from_another_class(tmp_path: Path) -> None:
    assert _edges(tmp_path, NESTED)[("N.cs::Third::Make", "N.cs::Shared")] == [24]


def test_a_name_only_other_classes_nest_is_refused(tmp_path: Path) -> None:
    # ``Inner`` is nested in ``First`` and ``Second``, and neither is around line 25.
    third = {callee for caller, callee in _edges(tmp_path, NESTED) if caller == "N.cs::Third::Make"}
    assert third == {"N.cs::Shared"}


def test_a_name_one_other_class_nests_still_resolves(tmp_path: Path) -> None:
    # One candidate: it may be inherited (``class Third : Outer``), as before.
    source = (
        "namespace A;\npublic class Outer\n{\n    public class Inner { }\n}\n"
        "public class Third : Outer\n{\n    void M() { var e = new Inner(); }\n}\n"
    )
    assert _edges(tmp_path, source)[("N.cs::Third::M", "N.cs::Outer::Inner")] == [8]


def test_a_constructor_no_other_type_shares_is_kept(tmp_path: Path) -> None:
    # Two types are named ``Inner``, and only ``Outer.Inner`` declares a constructor.
    source = (
        "namespace A;\npublic class Outer\n{\n    public class Inner { public Inner(int v) { } }\n"
        "    void M() { var e = new Inner(1); }\n}\n"
        "public class Other\n{\n    public class Inner { }\n}\n"
    )
    assert _edges(tmp_path, source)[("N.cs::Outer::M", "N.cs::Inner::Inner")] == [5]


def test_namespace_blocks_scope_a_top_level_type(tmp_path: Path) -> None:
    source = (
        "namespace A\n{\n    public class Source { }\n}\n"
        "namespace B\n{\n    public class Source { }\n"
        "    public class Tests\n    {\n        void M() { var s = new Source(); }\n    }\n}\n"
    )
    edges = _edges(tmp_path, source)
    assert {callee for caller, callee in edges if caller == "N.cs::Tests::M"} == {"N.cs::B::Source"}


def test_a_type_whose_id_another_scope_holds_is_refused(tmp_path: Path) -> None:
    # ``A.B.C`` and ``D.B.C`` are both ``N.cs::B::C``: one node, so no edge names it.
    source = (
        "namespace N;\npublic class A\n{\n    public class B\n    {\n        public class C { }\n"
        "        void M() { var c = new C(); }\n    }\n}\n"
        "public class D\n{\n    public class B\n    {\n        public class C { }\n    }\n}\n"
    )
    assert not any(caller == "N.cs::B::M" for caller, _ in _edges(tmp_path, source))
