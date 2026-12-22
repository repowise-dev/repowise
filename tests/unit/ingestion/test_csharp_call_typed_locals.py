"""C# ``var x = f(..)`` locals typed from the declared return type of ``f``."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from repowise.core.ingestion.call_resolver import CallResolver
from repowise.core.ingestion.languages.receiver_types import scan_call_assignments
from repowise.core.ingestion.models import FileInfo
from repowise.core.ingestion.parser import ASTParser

LIB = """namespace Acme;
public class Item {
    public Item(int n) { }
    public void Use() { }
}
public interface IRepo {
    Item Find(int id);
    System.Threading.Tasks.Task<Item> FindAsync(int id);
    System.Threading.Tasks.Task Save();
    Item[] All();
}
public class Factory {
    public static Item Make() { return new Item(1); }
    public Item Build() { return new Item(2); }
    public T Create<T>() { return default; }
    public Item Pick<Item>() { return default; }
}
"""


def _edges(tmp_path: Path, body: str) -> set[tuple[int, str, str]]:
    """``{(line, callee id, origin)}`` for the calls a ``Run`` method with *body* makes."""
    files = {
        "Lib.cs": LIB,
        "C.cs": (
            "namespace Acme;\npublic class C {\n"
            "    private Factory _f = new Factory();\n"
            "    public async System.Threading.Tasks.Task Run(IRepo repo) {\n"
            f"{body}"
            "    }\n}\n"
        ),
    }
    parser = ASTParser()
    parsed = {}
    for rel, text in files.items():
        (tmp_path / rel).write_text(text, encoding="utf-8")
        info = FileInfo(
            path=rel,
            abs_path=str(tmp_path / rel),
            language="csharp",
            size_bytes=len(text),
            git_hash="",
            last_modified=datetime.now(),
            is_test=False,
            is_config=False,
            is_api_contract=False,
            is_entry_point=False,
        )
        parsed[rel] = parser.parse_file(info, text.encode())
    resolver = CallResolver(parsed, {"C.cs": {"Lib.cs"}}, repo_path=str(tmp_path))
    return {
        (r.line, r.callee_id, r.origin) for r in resolver.resolve_file("C.cs", parsed["C.cs"].calls)
    }


USE = "Lib.cs::Item::Use"


@pytest.mark.parametrize(
    "assignment",
    [
        "var x = Factory.Make();",
        "var x = _f.Build();",
        "var x = repo.Find(1);",
        "var x = await repo.FindAsync(1);",
        "using var x = repo.Find(1);",
        "var x = repo.Find(\n            1);",
    ],
)
def test_a_local_from_a_call_takes_the_declared_return_type(
    tmp_path: Path, assignment: str
) -> None:
    body = f"        {assignment}\n        x.Use();\n"
    use_line = 6 + assignment.count("\n")
    assert (use_line, USE, "receiver_typed_import") in _edges(tmp_path, body)


@pytest.mark.parametrize(
    "assignment",
    [
        # Not awaited: the local holds the Task, not the Item.
        "var x = repo.FindAsync(1);",
        # Awaiting a plain Task yields nothing.
        "var x = await repo.Save();",
        # An array, a generic parameter and a longer expression type nothing here.
        "var x = repo.All();",
        "var x = _f.Create<Item>();",
        # The method's own type parameter, though a class shares its name.
        "var x = _f.Pick<Item>();",
        "var x = repo.Find(1).ToString();",
        "var x = repo.Find(1)\n            ?? null;",
    ],
)
def test_untypable_calls_leave_the_local_untyped(tmp_path: Path, assignment: str) -> None:
    body = f"        {assignment}\n        x.Use();\n"
    assert not any(callee == USE for _, callee, _ in _edges(tmp_path, body))


def test_a_class_with_constructors_still_types_its_factory_result(tmp_path: Path) -> None:
    """``Make`` returns ``Item``; resolving that name lands on a constructor first."""
    body = "        var x = Factory.Make();\n        x.Use();\n"
    assert (6, USE, "receiver_typed_import") in _edges(tmp_path, body)


def test_scan_reads_generic_and_awaited_calls() -> None:
    text = "var a = await svc.Get<Foo>(1);\nvar b = Make();\nvar c = Make() + 1;\n"
    found = scan_call_assignments(text, "csharp")
    assert [(a.name, a.receiver, a.target, a.awaited) for a in found] == [
        ("a", "svc", "Get", True),
        ("b", None, "Make", False),
    ]


def test_scan_reads_configure_await() -> None:
    text = (
        "var a = await repo.LoadAsync().ConfigureAwait(false);\n"
        "var b = repo.LoadAsync().ConfigureAwait(false);\n"
        "var c = await repo.LoadAsync().ConfigureAwait(false).ToString();\n"
    )
    found = scan_call_assignments(text, "csharp")
    assert [(a.name, a.receiver, a.target, a.awaited) for a in found] == [
        ("a", "repo", "LoadAsync", True),
    ]


def test_csharp_configure_await_types_local(tmp_path: Path) -> None:
    src = (
        "using System.Threading.Tasks;\n"
        "namespace Acme;\n"
        "public class Order { public void Ship() { } public void Cancel() { } }\n"
        "public class Repo { public Task<Order> LoadAsync() { return null; } }\n"
        "public class Use {\n"
        "    private readonly Repo repo = new Repo();\n"
        "    public async Task Plain() { var a = await repo.LoadAsync(); a.Ship(); }\n"
        "    public async Task Configured() { var b = await repo.LoadAsync().ConfigureAwait(false); b.Cancel(); }\n"
        "}\n"
    )
    from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder

    src_file = tmp_path / "Acme/Orders.cs"
    src_file.parent.mkdir(parents=True)
    src_file.write_text(src)
    ft = FileTraverser(tmp_path)
    files = list(ft.traverse())
    parser = ASTParser()
    builder = GraphBuilder(repo_path=tmp_path)
    for fi in files:
        builder.add_file(parser.parse_file(fi, Path(fi.abs_path).read_bytes()))
    builder.build()

    calls = {
        (u, v)
        for u, v, d in builder._graph.edges(data=True)
        if d.get("edge_type") == "calls" and "Use" in u
    }
    assert ("Acme/Orders.cs::Use::Configured", "Acme/Orders.cs::Order::Cancel") in calls
    assert ("Acme/Orders.cs::Use::Plain", "Acme/Orders.cs::Order::Ship") in calls


LAMBDA_LIB = """namespace Acme;
public class Item {
    public Item(int n) { }
    public void Use() { }
}
public interface ICfg { void AddMap(string name); }
public class Config {
    public Config(System.Action<ICfg> callback) { }
    public void Sink(Action<ICfg> a) { }
    public void Two(Action<ICfg, Item> pair) { }
    public void Seen(
        Action<ICfg> a,
        System.Collections.Generic.Dictionary<string, Item> seen
    ) { }
}
public class Tie {
    public void Over(Action<ICfg> a) { }
    public void Over(Action<Item> i) { }
}
public class Expr { }
public class Mixed {
    public Mixed(Expr e) { }
    public Mixed(System.Action<ICfg> callback) { }
}
public class Plain {
    public Plain(Expr e) { }
}
public class Outer {
    public Outer(Action<Inner> i) { }
}
public class Inner {
    public Inner(Action<ICfg> c) { }
    public void Hold2(Action<ICfg> c) { }
    public void Touch() { }
}
public class Generic {
    public void Create<T>(Action<T> cb) { }
}
public delegate void Handler(ICfg c);
public class Custom {
    public void Take(Handler h) { }
}
"""

ADD = "Lib.cs::ICfg::AddMap"


def _lambda_edges(tmp_path: Path, body: str) -> set[tuple[int, str, str]]:
    """``{(line, callee id, origin)}`` for the calls a ``Run`` method with *body* makes."""
    files = {
        "Lib.cs": LAMBDA_LIB,
        "C.cs": (
            f"namespace Acme;\npublic class C {{\n    public void Run() {{\n{body}    }}\n}}\n"
        ),
    }
    parser = ASTParser()
    parsed = {}
    for rel, text in files.items():
        (tmp_path / rel).write_text(text, encoding="utf-8")
        info = FileInfo(
            path=rel,
            abs_path=str(tmp_path / rel),
            language="csharp",
            size_bytes=len(text),
            git_hash="",
            last_modified=datetime.now(),
            is_test=False,
            is_config=False,
            is_api_contract=False,
            is_entry_point=False,
        )
        parsed[rel] = parser.parse_file(info, text.encode())
    resolver = CallResolver(parsed, {"C.cs": {"Lib.cs"}}, repo_path=str(tmp_path))
    return {
        (r.line, r.callee_id, r.origin) for r in resolver.resolve_file("C.cs", parsed["C.cs"].calls)
    }


@pytest.mark.parametrize(
    "call",
    [
        # The issue's fixture: a construction hands the literal over.
        'var c = new Config(cfg => { cfg.AddMap("a"); });',
        # A method call hands it over just the same.
        'Sink(cfg => cfg.AddMap("b"));',
        # A parenthesized parameter list is one more way to spell it.
        'Sink((cfg) => cfg.AddMap("c"));',
        # A later argument position, with ``Func``'s return left alone.
        "Two((other, item) => item.Use());",
    ],
)
def test_a_lambda_argument_takes_the_delegate_parameter_type(tmp_path: Path, call: str) -> None:
    """``new C(cfg => cfg.M())``'s ``cfg`` answers as ``C``'s delegate names it."""
    body = f"        {call}\n"
    callee = "Lib.cs::Item::Use" if "item.Use" in call else ADD
    assert (4, callee, "receiver_typed_import") in _lambda_edges(tmp_path, body)


def test_a_multi_parameter_delegate_types_each_lambda_parameter(tmp_path: Path) -> None:
    """``Action<ICfg, Item>`` hands its first argument to the first parameter."""
    body = '        Two((cfg, item) => { cfg.AddMap("a"); item.Use(); });\n'
    edges = _lambda_edges(tmp_path, body)
    assert (4, ADD, "receiver_typed_import") in edges
    assert (4, "Lib.cs::Item::Use", "receiver_typed_import") in edges


def test_a_nested_lambda_takes_each_delegate_parameter(tmp_path: Path) -> None:
    """The outer literal's parameter is typed, and so is the inner literal's."""
    body = (
        "        var o = new Outer(a => {\n"
        "            a.Touch();\n"
        '            var n = new Inner(b => { b.AddMap("n"); });\n'
        "        });\n"
    )
    edges = _lambda_edges(tmp_path, body)
    assert (5, "Lib.cs::Inner::Touch", "receiver_typed_import") in edges
    assert (6, ADD, "receiver_typed_import") in edges


def test_an_overload_tie_leaves_the_lambda_parameter_untyped(tmp_path: Path) -> None:
    """Two one-argument overloads of the name disagree, so nothing is typed."""
    body = '        Over(a => a.AddMap("x"));\n'
    edges = _lambda_edges(tmp_path, body)
    assert not [e for e in edges if e[1] in (ADD, "Lib.cs::Item::Use")]


def test_a_generic_delegate_parameter_stays_untyped(tmp_path: Path) -> None:
    """``Create<T>(Action<T> cb)``'s ``T`` is a type parameter, not the ``Item`` class."""
    body = "        Create(i => i.Use());\n"
    assert not [e for e in _lambda_edges(tmp_path, body) if e[1] == "Lib.cs::Item::Use"]


def test_a_custom_delegate_parameter_stays_untyped(tmp_path: Path) -> None:
    """``Handler``'s arguments are not in the signature, so the literal reads untyped."""
    body = '        Take(h => h.AddMap("x"));\n'
    assert not [e for e in _lambda_edges(tmp_path, body) if e[1] == ADD]


def test_a_generic_type_arguments_commas_do_not_count_as_arguments(tmp_path: Path) -> None:
    """A later ``Dictionary<string, Item>`` argument's commas are the type's."""
    body = (
        '        Seen(cfg => cfg.AddMap("a"),\n'
        "            new System.Collections.Generic.Dictionary<string, Item>());\n"
    )
    assert (4, ADD, "receiver_typed_import") in _lambda_edges(tmp_path, body)


def test_an_arity_mismatch_leaves_the_lambda_parameter_untyped(tmp_path: Path) -> None:
    """A one-parameter literal cannot take a two-argument delegate."""
    body = '        Two(c => c.AddMap("a"));\n'
    assert not [e for e in _lambda_edges(tmp_path, body) if e[1] == ADD]


def test_a_lambda_parameter_shadowing_a_field_keeps_the_delegate_type(tmp_path: Path) -> None:
    """A literal's parameter hides the field of the same name, as Dart's does."""
    files = {
        "Lib.cs": LAMBDA_LIB,
        "C.cs": (
            "namespace Acme;\npublic class C {\n"
            "    private readonly Item cfg;\n"
            '    public void Run() { var c = new Config(cfg => { cfg.AddMap("a"); }); }\n'
            "}\n"
        ),
    }
    parser = ASTParser()
    parsed = {}
    for rel, text in files.items():
        (tmp_path / rel).write_text(text, encoding="utf-8")
        info = FileInfo(
            path=rel,
            abs_path=str(tmp_path / rel),
            language="csharp",
            size_bytes=len(text),
            git_hash="",
            last_modified=datetime.now(),
            is_test=False,
            is_config=False,
            is_api_contract=False,
            is_entry_point=False,
        )
        parsed[rel] = parser.parse_file(info, text.encode())
    resolver = CallResolver(parsed, {"C.cs": {"Lib.cs"}}, repo_path=str(tmp_path))
    edges = {
        (r.line, r.callee_id, r.origin) for r in resolver.resolve_file("C.cs", parsed["C.cs"].calls)
    }
    assert (4, ADD, "receiver_typed_import") in edges


def test_a_qualified_callee_leaves_the_lambda_parameter_untyped(tmp_path: Path) -> None:
    """``mapper.Map(cfg => ..)``'s callee is qualified, so it is not read."""
    body = '        var c = Tie.Over(cfg => cfg.AddMap("x"));\n'
    # A qualified callee is refused on purpose; only the construction edge stays.
    assert not [e for e in _lambda_edges(tmp_path, body) if e[1] == ADD]


def test_a_class_overload_is_no_reading_for_a_lambda(tmp_path: Path) -> None:
    """``Mixed(Expr)`` cannot take the literal, so only the delegate overload reads."""
    body = '        var c = new Mixed(cfg => { cfg.AddMap("a"); });\n'
    assert (4, ADD, "receiver_typed_import") in _lambda_edges(tmp_path, body)


def test_a_class_parameter_alone_leaves_the_lambda_untyped(tmp_path: Path) -> None:
    """With no overload the literal can bind, nothing is read to type it."""
    body = '        var c = new Plain(a => a.AddMap("x"));\n'
    assert not [e for e in _lambda_edges(tmp_path, body) if e[1] == ADD]


def test_a_target_typed_new_reads_the_declared_type(tmp_path: Path) -> None:
    """``Config c = new(cfg => ..)`` types the literal from the left of the ``=``."""
    body = '        Config c = new(cfg => { cfg.AddMap("a"); });\n'
    assert (4, ADD, "receiver_typed_import") in _lambda_edges(tmp_path, body)


def test_a_target_typed_new_without_a_type_leaves_the_lambda_untyped(tmp_path: Path) -> None:
    """``var c = new(cfg => ..)`` names no type, so the literal reads untyped."""
    body = '        var c = new(cfg => cfg.AddMap("x"));\n'
    assert not [e for e in _lambda_edges(tmp_path, body) if e[1] == ADD]
