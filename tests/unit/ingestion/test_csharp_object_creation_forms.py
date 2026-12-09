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
